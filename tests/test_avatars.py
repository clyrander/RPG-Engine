from __future__ import annotations

import base64
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app.db.campaign_db import campaign_dir
from app.main import create_app
from app.services.image_cast import MAX_ANCHORS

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


def use_comfyui(game, image_server, lora_list):
    """Paint with ComfyUI, which has the given reply for its list of LoRAs."""
    changes = {"image_provider": "comfyui", "comfyui_base_url": "http://gpu:8188"}
    assert game.client.patch("/api/settings", json=changes).status_code == 200
    prompt_id = "0f5c2f3e-1111-4222-8333-444455556666"
    output = {"filename": "p.png", "subfolder": "", "type": "temp"}
    entry = {"outputs": {"7": {"images": [output]}}, "status": {"status_str": "success"}}

    def handle(request):
        image_server.requests.append(request)
        path = request.url.path
        if path == "/models/loras":
            return lora_list
        if path == "/prompt":
            return httpx.Response(200, json={"prompt_id": prompt_id})
        if path == "/view":
            return httpx.Response(200, content=PNG)
        return httpx.Response(200, json={prompt_id: entry})

    image_server.handle = handle


def queued_nodes(image_server):
    (request,) = [item for item in image_server.requests if item.url.path == "/prompt"]
    return json.loads(request.content)["prompt"]


@pytest.fixture
def paint_with_lora(game, call, mira, image_server):
    """Paint Mira with ComfyUI, which has the given reply for its list of LoRAs."""

    def send(lora_list=None, **changes):
        if lora_list is None:
            lora_list = httpx.Response(200, json=["elara_v1.safetensors"])
        sheet = {"lora_name": "elara_v1.safetensors", "lora_trigger": "elara_char"}
        call("PATCH", f"/characters/{mira['id']}", sheet | changes)
        assert game.client.patch("/api/settings", json={"image_model": "m"}).status_code == 200
        use_comfyui(game, image_server, lora_list)
        game.provider.reply = game.completion("portrait, candlelight")
        return call("POST", f"/characters/{mira['id']}/avatar")

    return send


def loaders(nodes):
    return [node["inputs"] for node in nodes.values() if node["class_type"] == "LoraLoader"]


def test_a_portrait_loads_the_lora_at_full_weight(game, paint_with_lora, image_server):
    assert paint_with_lora(lora_weight=1.3)["note"] is None
    nodes = queued_nodes(image_server)
    (lora,) = loaders(nodes)
    assert lora["lora_name"] == "elara_v1.safetensors"
    assert (lora["strength_model"], lora["strength_clip"]) == (1.3, 1.3)
    assert nodes["5"]["inputs"]["model"] == ["8", 0]
    assert nodes["2"]["inputs"]["text"] == "elara_char, red hair, portrait, candlelight"
    # The translator never learns of the file or its trigger word.
    assert "elara" not in game.provider.requests[-1].content.decode()


@pytest.mark.parametrize(
    ("lora_list", "noted"),
    [
        (httpx.Response(200, json=["other.safetensors"]), True),
        (httpx.Response(200, json=[]), True),
        (httpx.Response(500), False),
    ],
)
def test_a_portrait_without_the_lora_uses_the_appearance(
    game, paint_with_lora, image_server, lora_list, noted
):
    note = paint_with_lora(lora_list)["note"]
    assert ("elara_v1.safetensors" in (note or "")) is noted
    nodes = queued_nodes(image_server)
    assert loaders(nodes) == []
    assert nodes["2"]["inputs"]["text"] == "portrait, candlelight"
    assert "red hair" in game.prompt()


def test_a_portrait_with_a_weight_of_zero_loads_nothing(paint_with_lora, image_server):
    assert paint_with_lora(lora_weight=0)["note"] is None
    nodes = queued_nodes(image_server)
    assert loaders(nodes) == []
    assert nodes["2"]["inputs"]["text"] == "portrait, candlelight"
    assert "/models/loras" not in [item.url.path for item in image_server.requests]


def test_a_portrait_lora_needs_no_trigger_word(paint_with_lora, image_server):
    paint_with_lora(lora_trigger=None)
    nodes = queued_nodes(image_server)
    assert len(loaders(nodes)) == 1
    assert nodes["2"]["inputs"]["text"] == "portrait, candlelight"


def test_the_appearance_beside_a_portrait_trigger_word_is_short(
    game, paint_with_lora, image_server
):
    # Distinct tags, as repeated ones are dropped from a prompt anyway.
    tags = [f"freckle {number}" for number in range(30)]
    appearance = ", ".join(tags) + ". Usually wears: green cloak."
    paint_with_lora(visual_prompt=appearance)
    text = queued_nodes(image_server)["2"]["inputs"]["text"]
    anchors = text.removeprefix("elara_char, ").removesuffix(", portrait, candlelight")
    assert len(anchors) <= MAX_ANCHORS
    assert anchors.split(", ") == tags[: len(anchors.split(", "))]
    assert appearance in game.prompt()


def test_failed_painting_keeps_the_old_portrait(call, mira, upload, painter, files):
    old = upload()["avatar_path"]
    painter.reply = httpx.Response(400)
    call("POST", f"/characters/{mira['id']}/avatar", status=502)
    assert files() == [old]
    assert call("GET", "/state")["characters"][0]["avatar_path"] == old
