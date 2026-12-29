from __future__ import annotations

import base64
import json

import httpx
import pytest

from app.db.campaign_db import campaign_db_path, campaign_dir
from app.db.connection import open_db
from app.services import illustration_service, image_draft_service, turn_service

PNG = b"\x89PNG\r\n\x1a\n" + b"pixels"
ABILITIES = {"STR": 8, "DEX": 14, "CON": 13, "INT": 10, "WIS": 12, "CHA": 18}
PERSON = {"name": "Mira", "clothing": "wool cloak", "action": "waving"}
BRIEF = {"setting": "stone quay", "lighting": "lantern light", "present": [PERSON]}
MIRA = {"name": "Mira", "class_name": "Bard", "abilities": ABILITIES}


def picture():
    return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(PNG).decode()}]})


@pytest.fixture
def scene(game, image_server):
    """A turn played without pictures, so it has no brief, then set up to draft it."""
    game.answer("Mira waves. Hemligt prat. (OOC: more Brom)")
    game.play(text="Jag vinkar")
    changes = {"image_provider": "openrouter", "image_model": "some/image-model"}
    changes |= {"image_negative_prompt": "blurry"}
    assert game.client.patch("/api/settings", json=changes).status_code == 200
    game.provider.requests.clear()
    image_server.reply = picture()
    return game


def answers(scene, brief=BRIEF, tags="1girl, quay, wool cloak"):
    replies = [] if brief is None else [json.dumps({"scene_brief": brief})]
    scene.provider.replies = [scene.completion(text) for text in [*replies, tags]]


@pytest.fixture
def draft(call):
    def send(turn_id="turn-0001", *, status=200, **body):
        return call("POST", f"/turns/{turn_id}/image-draft", body or None, status=status)

    return send


@pytest.fixture
def queue(call):
    def send(*turn_ids, status=202):
        body = {"client_turn_ids": list(turn_ids) or ["turn-0001"]}
        return call("POST", "/image-drafts/queue", body, status=status)

    return send


@pytest.fixture
def stored(game, settings):
    def read(sql):
        with open_db(campaign_db_path(settings, game.slug)) as db:
            return [tuple(row) for row in db.execute(sql)]

    return read


def user_text(scene, index=-1):
    return json.loads(scene.provider.requests[index].content)["messages"][1]["content"]


def test_a_draft_is_written_without_painting_and_backfilled_once(
    scene, call, draft, image_server, stored
):
    # Opening the campaign asks for nothing.
    assert call("GET", "/image-drafts") == []
    scene.turns()
    assert scene.provider.requests == []

    answers(scene)
    made = draft()
    assert (made["status"], made["positive_prompt"]) == ("draft", "1girl, quay, wool cloak")
    assert (made["negative_prompt"], made["people"], made["note"]) == ("blurry", 1, None)
    assert "stone quay" not in json.dumps(made)
    assert image_server.requests == []
    assert len(scene.provider.requests) == 2
    assert "Jag vinkar" in user_text(scene, 0) and "OOC" not in user_text(scene, 0)
    assert stored("SELECT scene_brief FROM turns")[0][0]

    # The translator gets the brief and none of the story.
    asked = user_text(scene)
    assert "stone quay" in asked and "wool cloak" in asked
    assert not any(word in asked for word in ("Hemligt", "Jag vinkar", "Mira", "OOC"))

    scene.provider.requests.clear()
    answers(scene, brief=None, tags="quay")
    assert draft()["positive_prompt"] == "quay"
    assert len(scene.provider.requests) == 1
    assert len(call("GET", "/image-drafts")) == 1


def test_appearance_is_added_without_the_usual_clothes(scene, call, draft):
    body = MIRA | {"visual_prompt": "silver hair. Usually wears: iron armor."}
    call("POST", "/characters", body | {"lora_name": "mira.safetensors"}, status=201)
    answers(scene)
    draft()
    assert "silver hair" in user_text(scene)
    assert "iron armor" not in user_text(scene) and "safetensors" not in user_text(scene)
    assert "usually_wears: iron armor" in user_text(scene, 0)


def test_many_people_or_a_generalized_shot_describe_nobody(scene, call, draft):
    call("POST", "/characters", MIRA | {"visual_prompt": "silver hair"}, status=201)
    crowd = [PERSON, *({"name": name, "action": "drinking"} for name in ("Bo", "Li", "Ed"))]
    answers(scene, BRIEF | {"present": crowd})
    made = draft()
    assert (made["people"], made["atmosphere"]) == (4, True)
    asked = user_text(scene)
    assert "Number of people seen: 4" in asked
    assert not any(word in asked for word in ("silver hair", "drinking", "waving"))

    answers(scene, brief=None)
    assert draft(generalize=True)["atmosphere"] is True
    assert "silver hair" not in user_text(scene)


@pytest.mark.parametrize(
    "reply", [httpx.Response(403), "I will not describe that.", '{"scene_brief": {}}']
)
def test_a_refused_brief_leaves_an_empty_draft(scene, draft, queue, stored, reply):
    scene.provider.replies = [scene.completion(reply) if isinstance(reply, str) else reply]
    made = draft()
    assert (made["positive_prompt"], made["note"]) == ("", image_draft_service.NO_BRIEF)
    assert len(scene.provider.requests) == 1
    assert stored("SELECT scene_brief, status FROM turns") == [(None, "complete")]
    queue(status=409)


def test_a_failed_translation_shows_the_brief(scene, draft):
    brief = scene.completion(json.dumps({"scene_brief": BRIEF}))
    scene.provider.replies = [brief, httpx.Response(401)]
    made = draft()
    assert made["positive_prompt"] == "stone quay, lantern light, wool cloak, waving"
    assert made["note"] == image_draft_service.NO_TRANSLATION


def test_both_prompts_can_be_edited_and_are_painted_as_edited(
    scene, call, draft, queue, image_server, stored
):
    changes = {"image_provider": "comfyui", "comfyui_base_url": "http://gpu:8188"}
    assert scene.client.patch("/api/settings", json=changes).status_code == 200
    answers(scene)
    draft()
    edit = {"positive_prompt": "1girl, bare quay", "negative_prompt": ""}
    made = call("PATCH", "/image-drafts/turn-0001", edit)
    assert (made["positive_prompt"], made["negative_prompt"]) == ("1girl, bare quay", "")
    assert call("PATCH", "/image-drafts/turn-0001", {}) == made

    prompt_id = "0f5c2f3e-1111-4222-8333-444455556666"
    output = {"filename": "p.png", "subfolder": "", "type": "temp"}
    entry = {"outputs": {"7": {"images": [output]}}, "status": {"status_str": "success"}}
    image_server.replies = [
        httpx.Response(200, json={"prompt_id": prompt_id}),
        httpx.Response(200, json={prompt_id: entry}),
        httpx.Response(200, content=PNG),
    ]
    queue()
    nodes = json.loads(image_server.requests[0].content)["prompt"]
    texts = [n["inputs"]["text"] for n in nodes.values() if n["class_type"] == "CLIPTextEncode"]
    # The player's own terms are gone, and those of the rating are still added.
    assert texts == ["1girl, bare quay", "nsfw, nudity, sexual content, gore"]
    classes = {node["class_type"] for node in nodes.values()}
    assert not classes & {"LoraLoader", "ConditioningSetArea"}
    assert scene.turns()[0]["image"]["prompt"] == "1girl, bare quay"
    assert stored("SELECT * FROM image_drafts") == []


def test_a_failed_painting_returns_to_review_without_another_try(
    scene, call, draft, queue, image_server
):
    answers(scene)
    draft()
    image_server.reply = httpx.ConnectError("refused")
    queue()
    (made,) = call("GET", "/image-drafts")
    assert made["status"] == "draft" and "could not be reached" in made["note"]
    assert len(image_server.requests) == 1


@pytest.mark.parametrize("action", ["discard", "undo", "edit"])
def test_a_picture_no_longer_wanted_while_painting_is_dropped(
    scene, call, settings, draft, queue, image_server, stored, action
):
    answers(scene)
    draft()

    def handle(_request):
        # A queued one cannot be changed, only discarded.
        call("PATCH", "/image-drafts/turn-0001", {}, status=409)
        if action == "discard":
            call("DELETE", "/image-drafts/turn-0001", status=204)
        elif action == "undo":
            call("POST", "/turns/turn-0001/undo", {}, status=204)
        else:
            call("PATCH", "/turns/turn-0001", {"messages": {"0": "Mira bows."}})
        return picture()

    image_server.handle = handle
    queue()
    assert stored("SELECT * FROM scene_images") == []
    folder = campaign_dir(settings, scene.slug) / "assets" / "scenes"
    assert list(folder.glob("*")) == []
    left = [("draft", turn_service.STALE_DRAFT)] if action == "edit" else []
    assert stored("SELECT status, note FROM image_drafts") == left
    assert not illustration_service._queue


def test_a_batch_is_queued_whole_or_not_at_all(scene, draft, queue, stored):
    answers(scene)
    draft()
    queue("turn-0001", "turn-0009", status=404)
    assert stored("SELECT status FROM image_drafts") == [("draft",)]


def test_queued_drafts_are_not_painted_after_a_restart_or_import(
    scene, settings, draft, stored
):
    answers(scene)
    draft()
    with open_db(campaign_db_path(settings, scene.slug)) as db:
        db.execute("UPDATE image_drafts SET status = 'queued'")
    archive = scene.client.get(f"/api/campaigns/{scene.slug}/export").content
    copy = scene.client.post("/api/campaigns/import", content=archive)
    assert copy.status_code == 201, copy.text
    with open_db(campaign_db_path(settings, copy.json()["slug"])) as db:
        assert db.execute("SELECT status FROM image_drafts").fetchone()[0] == "draft"

    image_draft_service.release_all(settings, [scene.slug])
    assert stored("SELECT status, note FROM image_drafts") == [
        ("draft", image_draft_service.INTERRUPTED)
    ]


def test_drafting_needs_images_and_a_completed_turn(scene, draft):
    draft("turn-0009", status=404)
    scene.client.patch("/api/settings", json={"image_provider": "disabled"})
    draft(status=409)
    assert scene.provider.requests == []


def test_an_automatic_draft_never_asks_the_dungeon_master(scene, draft, stored):
    assert draft(automatic=True) is None
    assert scene.provider.requests == []
    assert stored("SELECT * FROM image_drafts") == []

    answers(scene)
    draft()
    scene.provider.requests.clear()
    answers(scene, brief=None, tags="quay")
    assert draft(automatic=True)["positive_prompt"] == "quay"
    assert len(scene.provider.requests) == 1
