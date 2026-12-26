from __future__ import annotations

import json
from dataclasses import replace

import httpx
import pytest

from app.errors import LlmError
from app.services import llm_service
from app.services.settings_service import OPENROUTER_BASE_URL, LlmConnection

KEY = "sk-or-v1-supersecret-abcd"
OPENROUTER = LlmConnection("openrouter", OPENROUTER_BASE_URL, KEY)
LOCAL = LlmConnection("custom", "http://localhost:11434/v1", None)
MESSAGES = [{"role": "user", "content": "Hej"}]


def completion(content):
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})


@pytest.fixture(autouse=True)
def sleeps(monkeypatch):
    waited = []
    monkeypatch.setattr(llm_service.time, "sleep", waited.append)
    return waited


def test_chat_sends_the_request_and_returns_the_text(provider):
    provider.reply = completion("Välkommen")
    assert llm_service.chat(OPENROUTER, "some/model", MESSAGES) == "Välkommen"
    (request,) = provider.requests
    assert str(request.url) == f"{OPENROUTER_BASE_URL}/chat/completions"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert json.loads(request.content) == {
        "model": "some/model",
        "messages": MESSAGES,
        "stream": False,
        "response_format": {"type": "json_object"},
    }


def test_local_servers_get_no_key_or_response_format(provider):
    provider.reply = completion("Hi")
    llm_service.chat(LOCAL, "llama", MESSAGES)
    (request,) = provider.requests
    assert "authorization" not in request.headers
    assert "response_format" not in json.loads(request.content)


def test_json_mode_can_be_turned_off(provider):
    provider.reply = completion("a harbour")
    for connection in (OPENROUTER, replace(LOCAL, json_mode=True)):
        llm_service.chat(connection, "m", MESSAGES, json_mode=False)
        assert "response_format" not in json.loads(provider.requests[-1].content)


@pytest.mark.parametrize(
    ("failure", "delay"),
    [
        (httpx.ConnectError("refused"), 1),
        (httpx.Response(500), 1),
        (httpx.Response(503, headers={"Retry-After": "soon"}), 1),
        (httpx.Response(429, headers={"Retry-After": "3"}), 3),
    ],
)
def test_temporary_failures_are_retried_once(provider, sleeps, failure, delay):
    provider.replies = [failure]
    provider.reply = completion("Hi")
    assert llm_service.chat(OPENROUTER, "m", MESSAGES) == "Hi"
    assert len(provider.requests) == 2
    assert sleeps == [delay]


@pytest.mark.parametrize("failure", [httpx.ConnectError("refused"), httpx.Response(502)])
def test_there_is_only_one_retry(provider, failure):
    provider.reply = failure
    with pytest.raises(LlmError):
        llm_service.chat(OPENROUTER, "m", MESSAGES)
    assert len(provider.requests) == 2


@pytest.mark.parametrize(
    "failure",
    [
        httpx.ReadTimeout("slow"),
        httpx.ConnectTimeout("asleep"),
        httpx.ReadError("dropped"),
        httpx.Response(400),
        httpx.Response(401, text=KEY),
        httpx.Response(402),
        httpx.Response(504),
        httpx.Response(429, headers={"Retry-After": "60"}),
    ],
)
def test_other_failures_are_not_retried(provider, sleeps, failure):
    provider.reply = failure
    with pytest.raises(LlmError) as caught:
        llm_service.chat(OPENROUTER, "m", MESSAGES)
    assert KEY not in caught.value.message
    assert len(provider.requests) == 1
    assert sleeps == []


@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(200, text="<html>"),
        httpx.Response(200, json={"error": {"code": 502, "message": KEY}}),
        httpx.Response(200, json={"choices": []}),
        httpx.Response(200, json=[]),
        completion(None),
        completion("  "),
        completion([{"type": "text"}]),
    ],
)
def test_unexpected_replies_are_clean_errors(provider, reply):
    provider.reply = reply
    with pytest.raises(LlmError) as caught:
        llm_service.chat(OPENROUTER, "m", MESSAGES)
    assert KEY not in caught.value.message
    assert len(provider.requests) == 1


@pytest.mark.parametrize(
    ("reason", "usage", "expected"),
    [
        ("length", {"prompt_tokens": 12}, (True, 12)),
        ("stop", {"prompt_tokens": 0}, (False, 0)),
        (None, None, (False, None)),
        (["length"], [12], (False, None)),
        ("stop", {"prompt_tokens": "12"}, (False, None)),
        ("stop", {"prompt_tokens": True}, (False, None)),
    ],
)
def test_the_end_and_the_token_count_are_read(provider, reason, usage, expected):
    choice = {"message": {"content": "Hi"}, "finish_reason": reason}
    provider.reply = httpx.Response(200, json={"choices": [choice], "usage": usage})
    reply = llm_service.chat(LOCAL, "m", MESSAGES)
    assert (reply, reply.cut_off, reply.prompt_tokens) == ("Hi", *expected)


def test_running_out_of_tokens_while_thinking_says_so(provider):
    choice = {"message": {"content": ""}, "finish_reason": "length"}
    provider.reply = httpx.Response(200, json={"choices": [choice]})
    with pytest.raises(LlmError, match="ran out of tokens"):
        llm_service.chat(LOCAL, "m", MESSAGES)


def test_text_that_sqlite_cannot_store_is_replaced(provider):
    content = b'{"choices": [{"message": {"content": "a\\ud800b"}}]}'
    provider.reply = httpx.Response(200, content=content)
    assert llm_service.chat(OPENROUTER, "m", MESSAGES) == "a?b"
