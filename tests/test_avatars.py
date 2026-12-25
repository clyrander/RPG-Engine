from __future__ import annotations

import base64
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app.db.campaign_db import campaign_dir
from app.main import create_app

PNG = b"\x89PNG\r\n\x1a\n" + b"pixels"
JPEG = b"\xff\xd8\xff" + b"pixels"
ABILITIES = {"STR": 8, "DEX": 14, "CON": 13, "INT": 10, "WIS": 12, "CHA": 18}


@pytest.fixture
def mira(call):
    body = {"name": "Mira", "class_name": "Bard", "abilities": ABILITIES}
    return call("POST", "/characters", body | {"visual_prompt": "red hair"}, status=201)


@pytest.fixture
def upload(game, mira):
    def send(data=PNG, *, status=200):
        url = f"/api/campaigns/{game.slug}/characters/{mira['id']}/avatar"
        response = game.client.put(url, content=data)
        assert response.status_code == status, response.text
        return response.json()

    return send


@pytest.fixture
def files(game, settings):
    folder = campaign_dir(settings, game.slug) / "assets" / "avatars"
    return lambda: sorted(f"avatars/{path.name}" for path in folder.glob("*"))


def test_portrait_is_stored_served_replaced_and_removed(game, call, mira, upload, files):
    first = upload()
    assert first == mira | {"avatar_path": first["avatar_path"]}
    assert files() == [first["avatar_path"]]
    url = f"/api/campaigns/{game.slug}/characters/{first['avatar_path']}"
    response = game.client.get(url)
    assert (response.content, response.headers["content-type"]) == (PNG, "image/png")
    assert "immutable" in response.headers["cache-control"]

    second = upload(JPEG)["avatar_path"]
    assert second.endswith(".jpg") and files() == [second]
    assert game.client.get(url).status_code == 404
    assert call("DELETE", f"/characters/{mira['id']}/avatar")["avatar_path"] is None
    assert files() == []


def test_bad_uploads_are_refused(game, upload, files):
    for data in (b"", b"<svg></svg>", b"GIF89a"):
        assert upload(data, status=422)["error"]["code"] == "invalid_image"
    upload(PNG + bytes(1024 * 1024), status=413)
    assert files() == []


def test_deleting_a_character_removes_the_portrait(call, mira, upload, files):
    upload()
    call("DELETE", f"/characters/{mira['id']}", status=204)
    assert files() == []


def test_undo_leaves_portraits_alone(game, call, upload, files):
    upload()
    game.answer("Ouch.", hp_changes=[{"character": "Mira", "type": "damage", "amount": 2}])
    game.play()
    newest = upload(JPEG)["avatar_path"]
    # A new portrait is no edit that undoing would lose.
    assert call("GET", "/state")["undo"]["warning"] is None
    call("POST", "/turns/turn-0001/undo", {}, status=204)
    (hero,) = call("GET", "/state")["characters"]
    assert (hero["hp_current"], hero["avatar_path"]) == (hero["hp_max"], newest)
    assert files() == [newest]


def test_portraits_survive_export_and_import(game, mira, upload):
    path = upload()["avatar_path"]
    exported = game.client.get(f"/api/campaigns/{game.slug}/export").content
    copy = game.client.post("/api/campaigns/import", content=exported).json()["slug"]
    response = game.client.get(f"/api/campaigns/{copy}/characters/{path}")
    assert (response.status_code, response.content) == (200, PNG)


def test_startup_removes_files_without_a_character(settings, upload, files):
    kept = upload()["avatar_path"]
    folder = next(settings.data_dir.glob("campaigns/*/assets/avatars"))
    (folder / f"{'0' * 32}.png").write_bytes(PNG)
    (folder / "mine.png").write_bytes(PNG)
    with TestClient(create_app(settings)):
        pass
    assert files() == sorted([kept, "avatars/mine.png"])


# --- Generating --------------------------------------------------------------


@pytest.fixture
def painter(game, image_server):
    changes = {"image_provider": "openrouter", "image_model": "m", "image_size": "1216x832"}
    assert game.client.patch("/api/settings", json=changes).status_code == 200
    game.provider.reply = game.completion("a bard with red hair")
    encoded = base64.b64encode(PNG).decode()
    image_server.reply = httpx.Response(200, json={"data": [{"b64_json": encoded}]})
    return image_server


def test_portrait_is_painted_from_the_appearance(game, call, mira, painter, files):
    hero = call("POST", f"/characters/{mira['id']}/avatar")
    assert files() == [hero["avatar_path"]]
    sent = json.loads(painter.requests[0].content)
    assert (sent["prompt"], sent["size"]) == ("a bard with red hair", "1024x1024")
    system, user = json.loads(game.provider.requests[0].content)["messages"]
    assert "red hair" in user["content"] and "Mira" not in user["content"]
    assert "PG-13" in system["content"] and "under 18" in system["content"]


def test_painting_needs_an_appearance(call, mira, painter):
    call("PATCH", f"/characters/{mira['id']}", {"visual_prompt": ""})
    error = call("POST", f"/characters/{mira['id']}/avatar", status=409)["error"]
    assert "Appearance" in error["message"]
    assert painter.requests == []


def test_failed_painting_keeps_the_old_portrait(call, mira, upload, painter, files):
    old = upload()["avatar_path"]
    painter.reply = httpx.Response(400)
    call("POST", f"/characters/{mira['id']}/avatar", status=502)
    assert files() == [old]
    assert call("GET", "/state")["characters"][0]["avatar_path"] == old
