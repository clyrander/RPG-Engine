"""The style of a campaign in its pictures, and what people and places in them look like."""

from __future__ import annotations

import base64
import json

import httpx
import pytest

from tests.test_blueprints import ABILITIES, CAMPAIGNS, SECRET, draft, make

PNG = b"\x89PNG\r\n\x1a\n" + b"pixels"
MINE, THEIRS = "mine.safetensors", "theirs.safetensors"
SETTINGS = {
    "image_provider": "comfyui",
    "comfyui_base_url": "http://gpu:8188",
    "image_model": MINE,
    "image_prompt_prefix": "score_9",
    "image_negative_prompt": "blurry",
}
UNWANTED = "nsfw, nudity, sexual content, gore"


@pytest.fixture
def server(image_server):
    """Both a ComfyUI with some models and an API like OpenAI's."""
    image_server.models = [MINE, THEIRS]
    output = {"filename": "a.png", "subfolder": "", "type": "output"}

    def handle(request):
        image_server.requests.append(request)
        path = request.url.path
        if path == "/models/checkpoints":
            if isinstance(image_server.models, Exception):
                raise image_server.models
            return httpx.Response(200, json=image_server.models)
        if path == "/prompt":
            return httpx.Response(200, json={"prompt_id": "abc"})
        if path == "/history/abc":
            entry = {"outputs": {"7": {"images": [output]}}}
            return httpx.Response(200, json={"abc": entry})
        if path.endswith("/images/generations"):
            encoded = base64.b64encode(PNG).decode()
            return httpx.Response(200, json={"data": [{"b64_json": encoded}]})
        return httpx.Response(200, content=PNG)

    image_server.handle = handle
    return image_server


@pytest.fixture
def studio(game, call, server):
    """Play a turn in a campaign made from a blueprint. Returns what illustrates it: a
    draft, painted as it is. Gives back the picture, or the draft if painting failed."""

    def sit_down(blueprint, answer="Fog.", *, npcs=(), brief=None, **changes):
        game.slug = make(game.client, blueprint, confirm_mature=True)["slug"]
        game.url = f"{CAMPAIGNS}/{game.slug}/turns"
        response = game.client.patch("/api/settings", json=SETTINGS | changes)
        assert response.status_code == 200, response.text
        reply = {"messages": [{"text": answer}], "scene_brief": brief or {"setting": "a room"}}
        reply["state_changes"] = {"npc_updates": [{"name": name} for name in npcs]}
        game.provider.reply = game.completion(json.dumps(reply))
        assert game.play().status_code == 200
        game.provider.reply = game.completion("a quay")
        game.provider.requests.clear()

        def draw():
            call("POST", "/turns/turn-0001/image-draft")
            call("POST", "/image-drafts/queue", {"client_turn_ids": ["turn-0001"]}, status=202)
            left = call("GET", "/image-drafts")
            return left[0] if left else game.turns()[0]["image"]

        return draw

    return sit_down


@pytest.fixture
def paint(call):
    def send():
        body = {"name": "Mira", "class_name": "Bard", "abilities": ABILITIES}
        body |= {"visual_prompt": "red hair"}
        hero = call("POST", "/characters", body, status=201)
        return call("POST", f"/characters/{hero['id']}/avatar")

    return send


def painted(server):
    """What the last workflow was filled in with."""
    sent = [item for item in server.requests if item.url.path == "/prompt"]
    nodes = json.loads(sent[-1].content)["prompt"]
    size, sampler = nodes["4"]["inputs"], nodes["5"]["inputs"]
    return {
        "model": nodes["1"]["inputs"]["ckpt_name"],
        "prompt": nodes["2"]["inputs"]["text"],
        "negative": nodes["3"]["inputs"]["text"],
        "size": (size["width"], size["height"]),
        "steps": sampler["steps"],
        "cfg": sampler["cfg"],
    }


# --- Tags and overrides ------------------------------------------------------


def test_without_a_style_nothing_changes(studio, server):
    image = studio(draft())()
    assert painted(server) == {
        "model": MINE,
        "prompt": "score_9, a quay",
        "negative": f"blurry, {UNWANTED}",
        "size": (1216, 832),
        "steps": 28,
        "cfg": 6,
    }
    assert image["prompt"] == "a quay"
    assert "/models/checkpoints" not in [item.url.path for item in server.requests]


def test_the_style_adds_its_tags_and_overrides_the_rest(studio, server, paint):
    style = {
        "positive": "oil painting,\nmuted colors",
        "negative": "sunshine",
        "checkpoint": THEIRS,
        "scene_size": "1024x768",
        "portrait_size": "832x1216",
        "steps": 40,
        "cfg": 0,
    }
    image = studio(draft(style_profile=style), image_size="1216x832")()
    expected = {
        "model": THEIRS,
        "prompt": "score_9, oil painting, muted colors, a quay",
        "negative": f"blurry, sunshine, {UNWANTED}",
        "size": (1024, 768),
        "steps": 40,
        "cfg": 0,
    }
    assert painted(server) == expected
    # The prompt shown with the picture describes only the scene, as before.
    assert image["prompt"] == "a quay"
    assert paint()["note"] is None
    assert painted(server) == expected | {"size": (832, 1216)}


@pytest.mark.parametrize(
    ("rating", "prompt"),
    [
        ("general", "score_9, rating_safe, ink, a quay"),
        ("sensitive", "score_9, rating_safe, ink, a quay"),
        ("nsfw", "score_9, ink, a quay"),
        ("explicit", "score_9, ink, a quay"),
    ],
)
def test_no_picture_is_tagged_as_explicit(studio, server, rating, prompt):
    style = {"positive": "ink", "rating_tags": True}
    studio(draft(content_rating=rating, style_profile=style))()
    assert painted(server)["prompt"] == prompt


def test_a_lowered_rating_leaves_out_tags_and_model_for_adults(studio, server, call):
    style = {"positive": "lewd", "negative": "sunshine", "checkpoint": THEIRS, "steps": 40}
    draw = studio(draft(content_rating="explicit", style_profile=style))
    draw()
    assert "lewd" in painted(server)["prompt"] and painted(server)["model"] == THEIRS
    call("PATCH", "", {"content_rating": "general"})
    draw()
    found = painted(server)
    assert (found["prompt"], found["model"], found["steps"]) == ("score_9, a quay", MINE, 40)
    assert found["negative"] == f"blurry, sunshine, {UNWANTED}"


# --- The model ---------------------------------------------------------------


def test_a_missing_model_is_replaced_and_told(studio, server, paint):
    server.models = [MINE]
    draw = studio(draft(style_profile={"checkpoint": THEIRS}))
    draw()
    assert painted(server)["model"] == MINE
    note = paint()["note"]
    assert THEIRS in note and "Settings" in note
    assert painted(server)["model"] == MINE


def test_an_unreachable_comfyui_leaves_the_draft(studio, server):
    server.models = httpx.ConnectError("refused")
    draw = studio(draft(style_profile={"checkpoint": THEIRS}))
    left = draw()
    assert left["status"] == "draft" and "could not be reached" in left["note"]
    assert not [item for item in server.requests if item.url.path == "/prompt"]


def test_a_workflow_that_names_its_own_model_and_steps_keeps_them(studio, server):
    node = {"class_type": "X", "inputs": {"text": "%prompt%", "steps": 9}}
    workflow = json.dumps({"1": node})
    style = {"checkpoint": THEIRS, "steps": 40}
    studio(draft(style_profile=style), comfyui_workflow=workflow)()
    (sent,) = [item for item in server.requests if item.url.path == "/prompt"]
    assert json.loads(sent.content)["prompt"]["1"]["inputs"] == {
        "text": "score_9, a quay",
        "steps": 9,
    }
    assert "/models/checkpoints" not in [item.url.path for item in server.requests]


@pytest.mark.parametrize(("size", "sent"), [("", None), ("512x512", "1024x768")])
def test_other_servers_keep_the_players_model(studio, server, size, sent):
    style = {"positive": "ink", "checkpoint": THEIRS, "scene_size": "1024x768", "steps": 40}
    changes = {"image_provider": "openrouter", "image_model": "some/model", "image_size": size}
    studio(draft(style_profile=style), **changes)()
    (request,) = server.requests
    body = {"model": "some/model", "prompt": "score_9, ink, a quay", "n": 1}
    assert json.loads(request.content) == (body | {"size": sent} if sent else body)


# --- People and places -------------------------------------------------------


CAST = {
    "locations": [
        {"name": "The Quay", "visual_tags": "wet stones", "secret": f"{SECRET} cellar"},
        {"name": "Salt Road", "visual_tags": "white dust"},
        {"name": "Undertow", "known": False, "visual_tags": f"{SECRET} coral"},
    ],
    "npcs": [
        {
            "name": "Ada Holm",
            "age": "45",
            "known": True,
            "visual_tags": "grey braid",
            "secrets": {"motive": f"{SECRET} gold"},
        },
        {"name": "Tomas", "visual_tags": "burned hands"},
        {"name": "Ebba", "visual_tags": f"{SECRET} robe"},
        {"name": "Odila", "known": True, "visual_tags": "oilskin coat"},
    ],
}
ANSWER = "Ada Holm and Tomas stand on the quay by the road. Ebba is in the Undertow."
SEEN = {
    "setting": "on the quay by the road",
    "present": [{"name": "Ada Holm"}, {"name": "Tomas"}],
    "absent": ["Ebba"],
}


def test_the_translator_is_told_what_the_named_and_known_look_like(studio, game):
    studio(draft(**CAST), ANSWER, npcs=["Tomas"], brief=SEEN)()
    prompt = game.prompt()
    assert "person A. looks: age 45, grey braid" in prompt
    # Not known at first, but the party has met him now.
    assert "person B. looks: burned hands" in prompt
    assert "Look of the place: wet stones" in prompt
    # Not named, or only by a word that any road has.
    assert "oilskin coat" not in prompt and "white dust" not in prompt
    # Neither secrets nor what is hidden, even if the story names it.
    assert SECRET not in game.provider.requests[-1].content.decode()


def test_a_sheet_comes_before_the_blueprint(studio, game, call):
    draw = studio(draft(**CAST), ANSWER, brief=SEEN)
    body = {"name": "ADA HOLM", "role": "npc", "class_name": "Bard", "abilities": ABILITIES}
    call("POST", "/characters", body | {"visual_prompt": "shaved head"}, status=201)
    draw()
    assert "shaved head" in game.prompt() and "grey braid" not in game.prompt()


# --- Portraits ---------------------------------------------------------------


def test_the_light_of_a_portrait_fits_the_campaign(studio, game, paint):
    parts = {"tone": {"description": "Neon and rain"}, "style_profile": {"positive": "film still"}}
    studio(draft(**parts))
    paint()
    request = game.provider.requests[-1].content.decode()
    assert "Neon and rain" in request and "film still" in request
    assert "always add one yourself" in request and "fantasy" not in game.prompt()


def test_without_a_tone_portraits_keep_their_light(studio, game, paint):
    studio(draft())
    paint()
    assert "fantasy lighting" in game.prompt()


def test_tags_for_adults_do_not_reach_a_lowered_portrait(studio, game, paint, call):
    studio(draft(content_rating="explicit", style_profile={"positive": "lewd"}))
    call("PATCH", "", {"content_rating": "general"})
    paint()
    assert "lewd" not in game.provider.requests[-1].content.decode()
