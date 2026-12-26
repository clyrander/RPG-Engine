"""Client for OpenAI-compatible LLM APIs.

Error messages never include the provider's reply, which may repeat the request.
"""

from __future__ import annotations

import logging
import time
from dataclasses import replace
from typing import Any

import httpx

from app.errors import LlmError
from app.services.settings_service import LlmConnection

logger = logging.getLogger(__name__)

MODEL_LIST_TIMEOUT = httpx.Timeout(15, connect=5)
UNLOAD_TIMEOUT = httpx.Timeout(15, connect=5)
# Local models can take minutes to answer.
CHAT_TIMEOUT = httpx.Timeout(300, connect=5)
# Long enough for a local server to load the model first.
TEST_TIMEOUT = httpx.Timeout(90, connect=5)
TEST_MESSAGES = [{"role": "user", "content": 'Reply with only this JSON: {"ready": true}'}]

# Not 504 or other timeouts: the reply may have been generated and billed already.
RETRY_STATUSES = frozenset({429, 500, 502, 503})
RETRY_DELAY = 1
MAX_RETRY_DELAY = 5


class Reply(str):
    """The text of a reply, and what the provider says about it.

    The size of the reply itself is left out on purpose: that of a plan would tell how much
    is in the secret notebook.
    """

    # The model ran out of tokens before it was done.
    cut_off: bool = False
    # The provider's own count for the whole prompt, if it gives one.
    prompt_tokens: int | None = None


def _prompt_tokens(data: dict[str, Any]) -> int | None:
    usage = data.get("usage")
    count = usage.get("prompt_tokens") if isinstance(usage, dict) else None
    return count if type(count) is int and count >= 0 else None


def _client(timeout: httpx.Timeout) -> httpx.Client:
    # Redirects stay off, so prompts and keys only go to the configured server.
    return httpx.Client(timeout=timeout, follow_redirects=False)


def _headers(connection: LlmConnection) -> dict[str, str]:
    if not connection.api_key:
        return {}
    return {"Authorization": f"Bearer {connection.api_key}"}


def _check_status(response: httpx.Response) -> None:
    if response.is_success:
        return
    status = response.status_code
    messages = {
        400: "The LLM provider did not accept the request. Check the model in Settings",
        401: "The LLM provider rejected the API key",
        402: "The LLM provider account is out of credit",
        403: "The LLM provider refused the request. Check the API key and content rules",
        404: "The LLM provider did not find the model or address. Check Settings",
        429: "The LLM provider is receiving too many requests. Try again shortly",
    }
    raise LlmError(messages.get(status, f"The LLM provider answered with status {status}"))


def _retry_delay(response: httpx.Response) -> int | None:
    """Seconds to wait before trying again, or None if it is not worth it."""
    if response.status_code not in RETRY_STATUSES:
        return None
    requested = response.headers.get("retry-after", "")
    delay = int(requested) if requested.isdecimal() else RETRY_DELAY
    return delay if delay <= MAX_RETRY_DELAY else None


def _request(
    connection: LlmConnection,
    method: str,
    path: str,
    *,
    timeout: httpx.Timeout,
    body: dict[str, Any] | None = None,
    retry: bool = False,
) -> httpx.Response:
    """Send a request, retrying at most once and only if no reply can be lost."""

    def send(client: httpx.Client) -> httpx.Response:
        return client.request(
            method, f"{connection.base_url}{path}", headers=_headers(connection), json=body
        )

    try:
        with _client(timeout) as client:
            delay: int | None = RETRY_DELAY
            try:
                response = send(client)
                delay = _retry_delay(response)
            except httpx.ConnectError:
                if not retry:
                    raise
            if retry and delay is not None:
                time.sleep(delay)
                response = send(client)
    except (httpx.ReadTimeout, httpx.WriteTimeout) as exc:
        raise LlmError("The LLM provider took too long to answer") from exc
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        raise LlmError("The LLM provider could not be reached") from exc
    _check_status(response)
    return response


def chat(
    connection: LlmConnection,
    model: str,
    messages: list[dict[str, str]],
    *,
    json_mode: bool = True,
    timeout: httpx.Timeout = CHAT_TIMEOUT,
    options: dict[str, float | int] | None = None,
) -> Reply:
    """Return the raw text of the model's reply.

    options are from settings_service.get_generation(). What is not in them is not sent, so
    the server's own defaults apply.
    """
    body: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "stream": False,
        **(options or {}),
    }
    if json_mode and (connection.provider == "openrouter" or connection.json_mode):
        # Some local servers reject this option, so there the player turns it on. The
        # parser copes without it.
        body["response_format"] = {"type": "json_object"}
    response = _request(
        connection, "POST", "/chat/completions", timeout=timeout, body=body, retry=True
    )
    try:
        data = response.json()
        choice = data["choices"][0]
        content = choice["message"]["content"]
        cut_off = choice.get("finish_reason") == "length"
    except (ValueError, LookupError, TypeError, AttributeError) as exc:
        raise LlmError("The LLM provider sent an unexpected reply") from exc
    if cut_off:
        logger.warning("A reply from the model %s was cut off, as it ran out of tokens", model)
    if not isinstance(content, str) or not content.strip():
        if cut_off:
            raise LlmError("The LLM ran out of tokens before it had written an answer")
        raise LlmError("The LLM sent an empty reply")
    # JSON can smuggle in lone surrogates, which SQLite cannot store.
    reply = Reply(content.encode("utf-8", "replace").decode())
    reply.cut_off, reply.prompt_tokens = cut_off, _prompt_tokens(data)
    return reply


def check(connection: LlmConnection, model: str) -> None:
    """Raise LlmError unless the model answers a request like those of the game.

    Listing models is not enough: that can work without a valid key or credit.
    """
    chat(connection, model, TEST_MESSAGES, timeout=TEST_TIMEOUT)


def unload(connection: LlmConnection, model: str) -> None:
    """Ask Ollama to remove a model from memory, once any answer it is writing is done.

    This uses Ollama's own API, as older versions ignore keep_alive below /v1. A failure is
    only logged, since the picture can often be made anyway.
    """
    native = replace(connection, base_url=connection.base_url.removesuffix("/v1"))
    body = {"model": model, "keep_alive": 0, "stream": False}
    try:
        _request(native, "POST", "/api/generate", timeout=UNLOAD_TIMEOUT, body=body)
    except LlmError as exc:
        logger.warning("Could not unload the model %s: %s", model, exc.message)


def list_models(connection: LlmConnection) -> list[str]:
    response = _request(connection, "GET", "/models", timeout=MODEL_LIST_TIMEOUT)
    try:
        return sorted({str(model["id"]) for model in response.json()["data"]})
    except (ValueError, KeyError, TypeError) as exc:
        raise LlmError("The LLM provider sent an unexpected model list") from exc
