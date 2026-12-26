from __future__ import annotations

import json

import httpx
import pytest

from app.db.connection import open_db
from app.services import llm_service, settings_service

API = "/api/settings"
KEY = "sk-or-v1-supersecret-abcd"
LOCAL = "http://localhost:11434/v1"


def patch(client, **changes):
    response = client.patch(API, json=changes)
    assert response.status_code == 200, response.text
    return response.json()


def stored_key(settings, provider):
    with open_db(settings.global_db_path) as conn:
        return settings_service.get_connection(conn, provider).api_key


def test_settings_require_a_session(anon):
    assert anon.get(API).status_code == 401
    assert anon.patch(API, json={}).status_code == 401
    assert anon.get(f"{API}/models?provider=openrouter").status_code == 401


def test_defaults_and_partial_updates(client):
    assert client.get(API).json()["llm_provider"] == "openrouter"
    patch(client, llm_model=" some/model ", prompt_translator_provider="custom")
    result = patch(client, prompt_translator_model="local")
    assert result["llm_model"] == "some/model"
    assert result["prompt_translator_provider"] == "custom"
    assert client.get(API).json() == result


def test_keys_are_masked_kept_when_omitted_and_removed_by_null(client, settings):
    response = client.patch(API, json={"openrouter_api_key": KEY})
    assert response.json()["openrouter_api_key"] == {"configured": True, "last_four": "abcd"}
    patch(client, llm_model="x")
    assert stored_key(settings, "openrouter") == KEY
    assert KEY not in response.text + client.get(API).text + client.get("/settings").text
    assert settings.global_db_path.stat().st_mode & 0o777 == 0o600

    result = patch(client, openrouter_api_key=None)
    assert result["openrouter_api_key"] == {"configured": False, "last_four": None}
    assert stored_key(settings, "openrouter") is None


def test_short_keys_are_not_hinted_at(client):
    result = patch(client, custom_api_key="secret")
    assert result["custom_api_key"] == {"configured": True, "last_four": None}


def test_connection_repr_hides_the_key():
    connection = settings_service.LlmConnection("custom", LOCAL, KEY)
    assert KEY not in repr(connection)


@pytest.mark.parametrize(
    ("url", "kept"),
    [
        ("http://LOCALHOST:11434/other/", True),
        ("http://localhost:1234/v1", False),
        ("https://localhost:11434/v1", False),
        ("http://evil.example:11434/v1", False),
        ("", False),
    ],
)
def test_custom_key_is_dropped_when_the_server_changes(client, url, kept):
    patch(client, custom_base_url=LOCAL, custom_api_key=KEY)
    assert patch(client, custom_base_url=url)["custom_api_key"]["configured"] is kept


def test_new_key_can_be_saved_with_a_new_server(client, settings):
    patch(client, custom_base_url=LOCAL, custom_api_key=KEY)
    patch(client, custom_base_url="http://gpu:8080/v1", custom_api_key="another-key")
    assert stored_key(settings, "custom") == "another-key"


@pytest.mark.parametrize(
    "body",
    [
        {"llm_provider": "other"},
        {"llm_model": None},
        {"unknown": "x"},
        {"openrouter_api_key": ""},
        {"openrouter_api_key": "hunter2\r\nX-Evil: 1"},
        {"custom_base_url": "ftp://hunter2"},
        {"custom_base_url": "http://user:hunter2@host/v1"},
        {"custom_base_url": "http://host/v1?key=hunter2"},
        {"custom_base_url": "http://host:hunter2/v1"},
    ],
)
def test_invalid_settings_are_rejected_without_echoing_them(client, body):
    response = client.patch(API, json=body)
    assert response.status_code == 422
    assert "hunter2" not in response.text


def test_models_are_listed_with_the_key_in_the_header(client, provider):
    patch(client, custom_base_url=f"{LOCAL}/", custom_api_key=KEY)
    response = client.get(f"{API}/models?provider=custom")
    assert response.json() == {"models": ["a/one", "b/two"]}
    (request,) = provider.requests
    assert str(request.url) == f"{LOCAL}/models"
    assert request.headers["authorization"] == f"Bearer {KEY}"


def test_custom_models_need_an_address(client, provider):
    assert client.get(f"{API}/models?provider=custom").status_code == 409
    assert provider.requests == []


@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(401, text=f"bad key {KEY}"),
        httpx.Response(302, headers={"Location": "http://evil.example/"}),
        httpx.Response(500),
        httpx.Response(200, text="<html>"),
        httpx.Response(200, json={"data": None}),
        httpx.Response(200, json=[]),
        httpx.ConnectError("refused"),
    ],
)
def test_provider_failures_are_clean_errors(client, provider, reply):
    patch(client, openrouter_api_key=KEY)
    provider.reply = reply
    response = client.get(f"{API}/models?provider=openrouter")
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "llm_error"
    assert KEY not in response.text
    assert len(provider.requests) == 1


@pytest.mark.parametrize(
    ("changes", "ready"),
    [
        ({}, False),
        ({"llm_model": "some/model"}, False),
        ({"openrouter_api_key": KEY}, False),
        ({"llm_model": "some/model", "openrouter_api_key": KEY}, True),
        ({"llm_provider": "custom", "llm_model": "llama"}, False),
        ({"llm_provider": "custom", "llm_model": "llama", "openrouter_api_key": KEY}, False),
        # Local servers need no key.
        ({"llm_provider": "custom", "llm_model": "llama", "custom_base_url": LOCAL}, True),
    ],
)
def test_the_llm_is_ready_when_a_turn_can_be_played(client, provider, changes, ready):
    provider.reply = httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})
    assert patch(client, **changes)["llm_ready"] is ready
    assert client.get(API).json()["llm_ready"] is ready
    assert client.post(f"{API}/test-llm").status_code == (204 if ready else 409)
    assert len(provider.requests) == ready


def test_the_test_asks_the_saved_model(client, provider):
    patch(client, llm_model="some/model", openrouter_api_key=KEY)
    provider.reply = httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})
    assert client.post(f"{API}/test-llm").status_code == 204
    (request,) = provider.requests
    body = json.loads(request.content)
    assert request.url.path.endswith("/chat/completions")
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert (body["model"], body["response_format"]) == ("some/model", {"type": "json_object"})


def test_a_custom_server_is_asked_for_json_only_if_turned_on(client, provider):
    provider.reply = httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})
    saved = patch(client, llm_provider="custom", llm_model="llama", custom_base_url=LOCAL)
    assert saved["custom_json_mode"] is False
    for value in (True, False):
        assert patch(client, custom_json_mode=value)["custom_json_mode"] is value
        assert client.get(API).json()["custom_json_mode"] is value
        assert client.post(f"{API}/test-llm").status_code == 204
        body = json.loads(provider.requests[-1].content)
        assert body.get("response_format") == ({"type": "json_object"} if value else None)


@pytest.mark.parametrize(
    ("reply", "message"),
    [
        (httpx.Response(401, text=f"bad key {KEY}"), "API key"),
        (httpx.Response(404), "model or address"),
        (httpx.ReadTimeout("slow"), "too long"),
    ],
)
def test_a_failed_test_says_why(client, provider, reply, message):
    patch(client, llm_model="some/model", openrouter_api_key=KEY)
    provider.reply = reply
    response = client.post(f"{API}/test-llm")
    assert (response.status_code, response.json()["error"]["code"]) == (502, "llm_error")
    assert message in response.json()["error"]["message"]
    assert KEY not in response.text


def test_real_client_does_not_follow_redirects():
    with llm_service._client(llm_service.MODEL_LIST_TIMEOUT) as client:
        assert client.follow_redirects is False
