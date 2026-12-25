from __future__ import annotations

import base64
import json
import sqlite3

import httpx
import pytest

from app.db import global_db
from app.db.connection import open_db
from app.db.migrations import GLOBAL_MIGRATIONS, migrate

API = "/api/campaigns"
PNG = b"\x89PNG\r\n\x1a\n" + b"pixels"
LIMITS = ("under 18", "Sexual violence is never depicted")


def system_prompt(game, index=-1) -> str:
    return json.loads(game.provider.requests[index].content)["messages"][0]["content"]


def test_mature_content_is_an_explicit_choice(client):
    slug = client.post(API, json={"display_name": "Veleria"}).json()["slug"]
    assert client.get(f"{API}/{slug}").json()["mature"] is False
    changed = client.patch(f"{API}/{slug}", json={"mature": True}).json()
    assert (changed["mature"], changed["display_name"]) == (True, "Veleria")
    # Another edit leaves it alone.
    assert client.patch(f"{API}/{slug}", json={"description": "Fog"}).json()["mature"] is True
    assert client.patch(f"{API}/{slug}", json={"mature": None}).status_code == 422
    created = client.post(API, json={"display_name": "Dark", "mature": True}).json()
    assert created["mature"] is True
    assert {item["slug"]: item["mature"] for item in client.get(API).json()} == {
        "veleria": True,
        "dark": True,
    }


def test_the_dungeon_master_gets_the_rating(game, call):
    game.play()
    assert "PG-13 heroic fantasy" in system_prompt(game)
    call("PATCH", "", {"mature": True})
    game.play("turn-0002")
    assert "Content rating: mature" in system_prompt(game)
    assert "PG-13" not in system_prompt(game)
    call("PATCH", "", {"mature": False})
    game.play("turn-0003")
    assert "PG-13 heroic fantasy" in system_prompt(game)
    for index in range(3):
        assert all(limit in system_prompt(game, index) for limit in LIMITS)


@pytest.mark.parametrize("mature", [False, True])
def test_the_prompt_translator_gets_the_rating(game, call, image_server, mature):
    call("PATCH", "", {"mature": mature})
    game.play()
    changes = {"image_provider": "openrouter", "image_model": "some/image-model"}
    changes |= {"prompt_translator_instructions": "Tags only"}
    assert game.client.patch("/api/settings", json=changes).status_code == 200
    game.provider.reply = game.completion("foggy harbour")
    picture = {"data": [{"b64_json": base64.b64encode(PNG).decode()}]}
    image_server.reply = httpx.Response(200, json=picture)
    call("POST", "/turns/turn-0001/image")
    prompt = system_prompt(game)
    assert prompt.startswith("Tags only")
    assert ("Content rating: mature" in prompt, "Content rating: PG-13" in prompt) == (
        mature,
        not mature,
    )
    assert all(limit in prompt for limit in LIMITS)


@pytest.mark.parametrize("mature", [False, True])
def test_the_negative_prompt_follows_the_rating(game, call, monkeypatch, mature):
    seen = []

    def generate(_server, options, _prompt):
        seen.append(options.negative_prompt)
        return PNG

    monkeypatch.setattr("app.services.image_service.generate_image", generate)
    call("PATCH", "", {"mature": mature})
    game.play()
    changes = {"image_provider": "comfyui", "comfyui_base_url": "http://localhost:8188"}
    changes |= {"image_model": "sdxl", "image_negative_prompt": "blurry"}
    assert game.client.patch("/api/settings", json=changes).status_code == 200
    call("POST", "/turns/turn-0001/image")
    assert seen == ["blurry" if mature else "blurry, nsfw, nudity, sexual content, gore"]


@pytest.mark.parametrize("mature", [False, True])
def test_an_import_never_turns_it_on(game, call, mature):
    call("PATCH", "", {"mature": mature})
    exported = game.client.get(f"{API}/{game.slug}/export").content
    copy = game.client.post(f"{API}/import", content=exported).json()
    assert (copy["mature"], copy["mature_turned_off"]) == (False, mature)
    assert game.client.get(f"{API}/{copy['slug']}").json()["mature"] is False


def test_existing_campaigns_are_upgraded_with_it_off(tmp_path):
    path = tmp_path / "global.db"
    migrate(path, GLOBAL_MIGRATIONS[:1], create=True)
    with open_db(path) as conn:
        conn.execute(
            "INSERT INTO campaigns (slug, display_name, created_at) VALUES ('old', 'Old', '')"
        )
    migrate(path, GLOBAL_MIGRATIONS)
    with open_db(path) as conn:
        old = global_db.get_campaign(conn, "old")
        assert old["mature"] == 0
        # The registry.json of a campaign deleted before the upgrade has no rating.
        del old["mature"]
        global_db.insert_campaign(conn, old | {"slug": "restored"})
        assert global_db.get_campaign(conn, "restored")["mature"] == 0
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE campaigns SET mature = 2")


@pytest.mark.parametrize(
    ("path", "script"), [("/", "campaigns.js"), ("/campaigns/new", "newcampaign.js")]
)
def test_campaign_forms_have_the_choice(client, path, script):
    assert 'name="mature" type="checkbox">' in client.get(path).text
    assert "elements.mature.checked" in client.get(f"/static/js/{script}").text
