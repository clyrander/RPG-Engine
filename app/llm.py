"""Async OpenAI-compatible chat client (OpenRouter by default) and status tag parsing."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Optional

import httpx

from . import ledger, models

logger = logging.getLogger("clyrander.llm")

REQUEST_TIMEOUT = httpx.Timeout(120.0, connect=10.0)
APP_REFERER = "https://github.com/clyrander/clyrander-rp-engine"
APP_TITLE = "Clyrander RP Engine"

# Matches <!-- STATUS: ... --> anywhere; tolerant of case, spacing and newlines.
STATUS_RE = re.compile(r"<!--\s*STATUS\s*:(?P<body>.*?)-->", re.IGNORECASE | re.DOTALL)
FIELD_RE = re.compile(
    r"(?P<key>location|time|weather)\s*=\s*"
    r"(?:\"(?P<v1>[^\"]*)\"|\u201c(?P<v2>[^\u201d]*)\u201d|'(?P<v3>[^']*)')",
    re.IGNORECASE,
)
# Some models wrap the comment in a code fence; drop empty fences left behind.
EMPTY_FENCE_RE = re.compile(r"```[a-zA-Z]*\s*```")


# Optional transport override (e.g. httpx.MockTransport) used by tests.
transport_override: Optional[httpx.AsyncBaseTransport] = None


class LLMError(Exception):
    """A user-presentable error from the LLM layer."""


@dataclass
class ParsedReply:
    text: str
    status: dict[str, str] = field(default_factory=dict)


@dataclass
class LLMConfig:
    api_key: str
    base_url: str
    model: str
    temperature: float = 0.8
    max_tokens: int = 1200


def parse_status(raw: str) -> ParsedReply:
    """Extract the last STATUS tag's fields and strip every STATUS tag from the text."""
    status: dict[str, str] = {}
    matches = list(STATUS_RE.finditer(raw or ""))
    if matches:
        for m in FIELD_RE.finditer(matches[-1].group("body")):
            value = (m.group("v1") or m.group("v2") or m.group("v3") or "").strip()
            if value:
                status[m.group("key").lower()] = value[:200]
    text = STATUS_RE.sub("", raw or "")
    # LEDGER tags are machine-only; never let them reach rendered prose.
    text = ledger.strip_ledger_tags(text)
    text = EMPTY_FENCE_RE.sub("", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return ParsedReply(text=text, status=status)


def _to_float(value: Optional[str], default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _to_int(value: Optional[str], default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


async def load_config() -> LLMConfig:
    s = await models.get_all_settings()
    return LLMConfig(
        api_key=(s.get("llm_api_key") or "").strip(),
        base_url=(s.get("llm_base_url") or "https://openrouter.ai/api/v1").rstrip("/"),
        model=(s.get("llm_model") or "deepseek/deepseek-chat").strip(),
        temperature=_to_float(s.get("llm_temperature"), 0.8),
        max_tokens=_to_int(s.get("llm_max_tokens"), 1200),
    )


def completions_url(base_url: str) -> str:
    base = base_url.rstrip("/")
    return base if base.endswith("/chat/completions") else f"{base}/chat/completions"


async def chat_completion(messages: list[dict], config: LLMConfig,
                          transport: Optional[httpx.AsyncBaseTransport] = None) -> str:
    """Send a chat completion request and return the raw assistant content."""
    if not config.api_key:
        raise LLMError("No API key configured. Add one in Settings.")
    headers = {
        "Authorization": f"Bearer {config.api_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": APP_REFERER,
        "X-Title": APP_TITLE,
    }
    payload = {"model": config.model, "messages": messages,
               "temperature": config.temperature, "max_tokens": config.max_tokens}
    try:
        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT,
                                     transport=transport or transport_override) as client:
            resp = await client.post(completions_url(config.base_url), json=payload, headers=headers)
    except httpx.TimeoutException as exc:
        raise LLMError("The model took too long to respond. Please try again.") from exc
    except httpx.HTTPError as exc:
        logger.error("LLM connection error: %s", exc)
        raise LLMError("Could not reach the LLM API. Check the Base URL and your network.") from exc

    if resp.status_code != 200:
        detail = ""
        try:
            detail = resp.json().get("error", {}).get("message", "")
        except ValueError:
            detail = resp.text[:200]
        logger.error("LLM API returned %s: %s", resp.status_code, detail)
        hints = {401: "The API key was rejected.", 402: "Insufficient credits on the API account.",
                 404: "Model or endpoint not found. Check the Model ID and Base URL.",
                 429: "Rate limited by the provider. Wait a moment and try again."}
        raise LLMError(hints.get(resp.status_code, f"LLM API error ({resp.status_code}).")
                       + (f" Details: {detail}" if detail else ""))

    try:
        data = resp.json()
        content = data["choices"][0]["message"]["content"] or ""
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise LLMError("The LLM API returned an unexpected response format.") from exc
    if not content.strip():
        raise LLMError("The model returned an empty reply. Please try again.")
    return content


async def inject_financial_context(messages: list[dict], thread_id: int,
                                   current_time: Optional[str],
                                   accounts: Optional[list] = None) -> list[dict]:
    """Prepend the thread's [FINANCIAL STATE] block to the system message (no-op without accounts)."""
    block = await ledger.build_financial_context(thread_id, current_time, accounts)
    if not block:
        return messages
    out = [dict(m) for m in messages]
    if out and out[0].get("role") == "system":
        out[0]["content"] = f"{block}\n\n{out[0].get('content') or ''}"
    else:
        out.insert(0, {"role": "system", "content": block})
    return out


async def generate_reply(messages: list[dict],
                         transport: Optional[httpx.AsyncBaseTransport] = None) -> tuple[str, ParsedReply]:
    """Call the configured model and return (raw_content, parsed_reply)."""
    config = await load_config()
    raw = await chat_completion(messages, config, transport=transport)
    parsed = parse_status(raw)
    if not parsed.text:
        raise LLMError("The model replied with only a status tag. Please try again.")
    if not parsed.status:
        logger.warning("Reply from model '%s' contained no STATUS tag", config.model)
    return raw, parsed
