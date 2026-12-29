"""Temperature, Top P and the reply limit for each use of a language model."""

from __future__ import annotations

import base64
import json

import httpx
import pytest

from app.db.connection import open_db
from app.db.global_db import read_settings
from app.services import memory_service, settings_service

API = "/api/settings"
USES = ("turn", "plan", "summary", "draft", "image_prompt")
OPTIONS = ("temperature", "top_p", "max_tokens")
NAMES = [f"{use}_{option}" for use in USES for option in OPTIONS]
PNG = b"\x89PNG\r\n\x1a\n" + b"pixels"


@pytest.fixture
def planning():
    """Use the real planning here."""


@pytest.fixture
def play_all(game, image_server, monkeypatch):
    """Make a request of every kind, and return the generation settings in each."""
    monkeypatch.setattr(memory_service, "SUMMARIZE_AT_TURNS", 2)
    monkeypatch.setattr(memory_service, "KEEP_RECENT_TURNS", 1)
    encoded = base64.b64encode(PNG).decode()
    image_server.reply = httpx.Response(200, json={"data": [{"b64_json": encoded}]})
    images = {"image_provider": "openrouter", "image_model": "m"}
    assert game.client.patch(API, json=images).status_code == 200
    sent = {}

    def handle(request):
        body = json.loads(request.content)
        system = body["messages"][0]["content"]
        if "preparing in secret" in system:
            use, reply = "plan", "no plan"
        elif system.startswith("You are the Dungeon Master"):
            use, reply = "turn", '{"messages": [{"text": "Fog."}], "scene_brief": {"setting": "quay"}}'
        elif system.startswith("You help the author"):
            use, reply = "draft", '{"draft": {"premise": "Fog"}}'
        elif system.startswith("You keep the memory"):
            use, reply = "summary", "They met Mira."
        else:
            use, reply = "image_prompt", "a harbour"
        sent.setdefault(use, []).append({key: body[key] for key in OPTIONS if key in body})
        return game.completion(reply)

    game.provider.handle = handle

    def play():
        for number in (1, 2):
            assert game.play(f"turn-{number:04}").status_code == 200
        response = game.client.post(f"{game.url}/turn-0002/image-draft")
        assert response.status_code == 200, response.text
        head = {"format": "rpg-engine-campaign", "schema_version": 1}
        body = {"blueprint": head, "sections": ["premise"]}
        response = game.client.post("/api/blueprints/generate", json=body)
        assert response.status_code == 200, response.text
        assert set(sent) == set(USES)
        return sent

    return play


def default(use):
    """Only image prompts have a setting of their own."""
    return {"temperature": 0.2} if use == "image_prompt" else {}


def test_only_image_prompts_have_a_default(play_all):
    for use, requests in play_all().items():
        assert all(options == default(use) for options in requests), use


@pytest.mark.parametrize("use", USES)
def test_settings_are_sent_only_for_their_use(game, play_all, use):
    # Zero is a choice, unlike empty.
    values = {"temperature": 0, "top_p": 0.9, "max_tokens": 1234}
    changes = {f"{use}_{name}": value for name, value in values.items()}
    assert game.client.patch(API, json=changes).status_code == 200
    for other, requests in play_all().items():
        expected = values if other == use else default(other)
        assert all(options == expected for options in requests), other


def test_one_setting_does_not_bring_the_others(game, play_all):
    assert game.client.patch(API, json={"turn_temperature": 0.7}).status_code == 200
    assert all(options == {"temperature": 0.7} for options in play_all()["turn"])


def test_settings_are_unset_by_default_saved_and_removed(client, settings):
    result = client.get(API).json()
    assert [result[name] for name in NAMES] == [None] * len(NAMES)
    values = {"temperature": 0.7, "top_p": 1, "max_tokens": 64}
    changes = {f"{use}_{name}": value for use in USES for name, value in values.items()}
    assert client.patch(API, json=changes).json().items() >= changes.items()
    assert client.get(API).json().items() >= changes.items()
    with open_db(settings.global_db_path) as conn:
        assert settings_service.get_generation(conn, "plan") == values
        client.patch(API, json=dict.fromkeys(NAMES))
        assert settings_service.get_generation(conn, "plan") == {}
        assert not read_settings(conn).keys() & set(NAMES)


@pytest.mark.parametrize("use", USES)
@pytest.mark.parametrize(
    ("option", "literals"),
    [
        ("temperature", ["-0.1", "2.1", '"0.7"', '"hunter2"', "true", "NaN", "Infinity"]),
        ("top_p", ["0", "-1", "1.1", '"1"', "true", "NaN"]),
        ("max_tokens", ["0", "63", "200001", "100.5", '"100"', "true", "NaN"]),
    ],
)
def test_invalid_values_are_rejected_and_change_nothing(client, use, option, literals):
    name = f"{use}_{option}"
    assert client.patch(API, json={name: 1 if option != "max_tokens" else 100}).status_code == 200
    before = client.get(API).json()
    for literal in literals:
        # Written by hand, as the client refuses to send NaN.
        response = client.patch(
            API,
            content=f'{{"{name}": {literal}}}',
            headers={"Content-Type": "application/json"},
        )
        assert response.status_code == 422, literal
        assert name in response.json()["error"]["message"]
        assert "hunter2" not in response.text
    assert client.get(API).json() == before


def test_the_page_has_a_field_for_each_setting(client):
    page = client.get("/settings").text
    assert all(f'name="{name}"' in page for name in NAMES)
