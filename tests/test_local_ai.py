"""Local servers: the /v1 of addresses, unloading Ollama models and portrait prompts."""

from __future__ import annotations

import base64
import json

import httpx
import pytest

from app.db.connection import open_db
from app.db.global_db import write_settings
from app.services import settings_service

API = "/api/settings"
PNG = b"\x89PNG\r\n\x1a\n" + b"pixels"
ABILITIES = {"STR": 8, "DEX": 14, "CON": 13, "INT": 10, "WIS": 12, "CHA": 18}
OLLAMA = {
    "llm_provider": "custom",
    "llm_model": "dm",
    "custom_base_url": "http://gpu:11434",
    "image_provider": "custom",
    "image_base_url": "http://gpu:8080/v1",
    "image_model": "sdxl",
    "ollama_unload": True,
}


@pytest.mark.parametrize(
    ("url", "saved"),
    [
        ("http://192.168.1.5:11434", "http://192.168.1.5:11434/v1"),
        ("http://192.168.1.5:11434/", "http://192.168.1.5:11434/v1"),
        ("http://192.168.1.5:11434/v1/", "http://192.168.1.5:11434/v1"),
        ("https://example.com/llm/api", "https://example.com/llm/api"),
        ("", ""),
    ],
)
def test_the_api_path_is_added_if_there_is_none(client, url, saved):
    body = {"custom_base_url": url, "comfyui_base_url": "http://gpu:8188"}
    result = client.patch(API, json=body).json()
    assert (result["custom_base_url"], result["comfyui_base_url"]) == (saved, "http://gpu:8188")


def test_addresses_saved_earlier_get_the_api_path_too(client, settings):
    with open_db(settings.global_db_path) as conn:
        write_settings(conn, {"custom_base_url": "http://gpu:11434"})
        assert settings_service.get_connection(conn, "custom").base_url == "http://gpu:11434/v1"


@pytest.fixture
def paint(game, call, image_server):
    """Paint a portrait with some settings, and return the requests in the order sent."""
    body = {"name": "Mira", "class_name": "Bard", "abilities": ABILITIES, "species": "Elf"}
    body |= {"visual_prompt": "red hair", "secrets": "Sank the Gull", "backstory": "Orphan"}
    mira = call("POST", "/characters", body, status=201)
    encoded = base64.b64encode(PNG).decode()
    sent = []

    def translate(request):
        sent.append(request)
        if request.url.path == "/api/generate":
            return game.unload_reply
        return game.completion("a bard")

    def draw(request):
        sent.append(request)
        return httpx.Response(200, json={"data": [{"b64_json": encoded}]})

    game.unload_reply = httpx.Response(200, json={"done": True})
    game.provider.handle, image_server.handle = translate, draw

    def send(**changes):
        assert game.client.patch(API, json=OLLAMA | changes).status_code == 200
        call("POST", f"/characters/{mira['id']}/avatar")
        return [(item.url.path, json.loads(item.content)) for item in sent]

    send.game = game
    return send


def unloaded(requests):
    return [body["model"] for path, body in requests if path == "/api/generate"]


def test_models_are_unloaded_between_the_prompt_and_the_picture(paint):
    requests = paint(prompt_translator_provider="custom", prompt_translator_model="small")
    assert [path for path, _ in requests] == [
        "/v1/chat/completions",
        "/api/generate",
        "/api/generate",
        "/v1/images/generations",
    ]
    assert unloaded(requests) == ["dm", "small"]
    assert requests[1][1]["keep_alive"] == 0


@pytest.mark.parametrize(
    ("changes", "models"),
    [
        ({}, ["dm"]),
        ({"prompt_translator_provider": "custom", "prompt_translator_model": "dm"}, ["dm"]),
        ({"ollama_unload": False}, []),
        # Nothing on this graphics card is needed.
        ({"image_provider": "openrouter"}, []),
        ({"llm_provider": "openrouter"}, []),
    ],
)
def test_only_the_models_in_the_way_are_unloaded(paint, changes, models):
    assert unloaded(paint(**changes)) == models


@pytest.mark.parametrize("reply", [httpx.Response(404), httpx.Response(500)])
def test_the_picture_is_made_even_if_unloading_fails(paint, reply):
    paint.game.unload_reply = reply
    assert paint()[-1][0] == "/v1/images/generations"


def test_unloading_is_off_by_default_and_remembered(client):
    assert client.get(API).json()["ollama_unload"] is False
    for value in (True, False):
        assert client.patch(API, json={"ollama_unload": value}).json()["ollama_unload"] is value
        assert client.get(API).json()["ollama_unload"] is value


def test_portraits_get_light_and_a_setting_but_no_secrets(paint):
    # Also with instructions of the player's own.
    requests = paint(prompt_translator_instructions="Tags only")
    system, user = (message["content"] for message in requests[0][1]["messages"])
    assert "fantasy lighting" in user and "dark fantasy environment" in user
    assert "warm glow" in user
    assert "Elf, red hair" in user
    assert "simple dark background" not in user
    assert not any(text in system + user for text in ("Gull", "Orphan", "Mira"))
    # The built-in text leaves the kind of light to the request, as campaigns differ.
    assert "fantasy" not in settings_service.TRANSLATOR_INSTRUCTIONS
