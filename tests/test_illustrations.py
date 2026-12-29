"""Painting an approved draft, serving the picture and the queue for the graphics card."""

from __future__ import annotations

import base64
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from app.db.campaign_db import campaign_dir
from app.services import illustration_service, settings_service
from app.services.illustration_service import MAX_PROMPT, clean_prompt

PNG = b"\x89PNG\r\n\x1a\n" + b"pixels"
WEBP = b"RIFF\0\0\0\0WEBP" + b"pixels"
ABILITIES = {"STR": 8, "DEX": 14, "CON": 13, "INT": 10, "WIS": 12, "CHA": 18}
BRIEF = {"setting": "foggy harbour", "present": [{"name": "Mira", "action": "waving"}]}


def picture(data=PNG):
    return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(data).decode()}]})


@pytest.fixture
def scene(game, image_server):
    """A turn with a scene brief, and a translator that answers."""
    changes = {"image_provider": "openrouter", "image_model": "some/image-model"}
    changes |= {"image_prompt_prefix": "score_9"}
    assert game.client.patch("/api/settings", json=changes).status_code == 200
    reply = {"messages": [{"text": "Mira waves."}], "scene_brief": BRIEF}
    game.provider.reply = game.completion(json.dumps(reply))
    game.play()
    game.provider.reply = game.completion("foggy harbour, lantern light")
    game.provider.requests.clear()
    image_server.reply = picture()
    return game


@pytest.fixture
def draft(call):
    return lambda status=200: call("POST", "/turns/turn-0001/image-draft", status=status)


@pytest.fixture
def paint(call):
    def send():
        body = {"client_turn_ids": ["turn-0001"]}
        return call("POST", "/image-drafts/queue", body, status=202)

    return send


@pytest.fixture
def draw(scene, draft, paint):
    """Draft, approve and paint. Returns the picture of the turn afterwards."""

    def send():
        draft()
        paint()
        return scene.turns()[0]["image"]

    return send


@pytest.fixture
def files(game, settings):
    folder = campaign_dir(settings, game.slug) / "assets" / "scenes"
    return lambda: sorted(path.name for path in folder.glob("*"))


def test_a_queued_draft_is_painted_and_served(scene, image_server, draw, files):
    image = draw()
    assert image["prompt"] == "foggy harbour, lantern light"
    assert files() == [image["filename"]]
    sent = json.loads(image_server.requests[0].content)
    assert sent["prompt"] == "score_9, foggy harbour, lantern light"

    response = scene.client.get(f"/api/campaigns/{scene.slug}/scene-images/{image['filename']}")
    assert (response.status_code, response.content) == (200, PNG)
    assert response.headers["content-type"] == "image/png"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"].startswith("private")


def test_a_picture_is_replaced_and_kept_if_that_fails(scene, image_server, draw, files):
    draw()
    image_server.reply = picture(WEBP)
    image = draw()
    assert image["filename"].endswith(".webp")
    assert files() == [image["filename"]]

    image_server.reply = httpx.ConnectError("refused")
    assert draw() == image
    assert files() == [image["filename"]]
    assert not illustration_service._queue


def test_playing_goes_on_while_the_turn_is_pending(scene, image_server, draw):
    seen = []

    def handle(_request):
        seen.append(scene.turns()[0]["image_pending"])
        assert scene.play("turn-0002").status_code == 200
        return picture()

    image_server.handle = handle
    image = draw()
    assert seen == [True]
    turns = scene.turns()
    assert [turn["image"] for turn in turns] == [image, None]
    assert turns[0]["image_pending"] is False


@pytest.mark.parametrize("action", ["regenerate", "delete"])
def test_the_picture_of_a_turn_that_is_gone_is_dropped(
    scene, settings, call, image_server, draft, paint, action
):
    def handle(_request):
        if action == "regenerate":
            call("POST", "/turns/turn-0001/regenerate", {"client_turn_id": "turn-0002"})
        else:
            call("DELETE", "", status=204)
        return picture()

    draft()
    image_server.handle = handle
    paint()
    assert not list(settings.data_dir.rglob("*.png"))


def test_scenes_and_portraits_wait_in_the_same_queue(scene, call, image_server, draft, paint):
    body = {"name": "Mira", "class_name": "Bard", "abilities": ABILITIES}
    mira = call("POST", "/characters", body | {"visual_prompt": "red hair"}, status=201)
    draft()
    with ThreadPoolExecutor(2) as pool:
        with illustration_service.in_turn():
            sent = [pool.submit(paint)]
            wait_for_queue(2)
            sent.append(pool.submit(call, "POST", f"/characters/{mira['id']}/avatar"))
            wait_for_queue(3)
            assert image_server.requests == []
        for item in sent:
            item.result(timeout=10)
    assert len(image_server.requests) == 2


def test_the_translator_can_be_another_server(scene, draft):
    changes = {"prompt_translator_provider": "custom", "prompt_translator_model": "local"}
    changes |= {"custom_base_url": "http://localhost:11434/v1"}
    changes |= {"prompt_translator_instructions": "Tags only"}
    scene.client.patch("/api/settings", json=changes)
    draft()
    (request,) = scene.provider.requests
    assert request.url.host == "localhost"
    assert "authorization" not in request.headers
    body = json.loads(request.content)
    assert body["model"] == "local" and "response_format" not in body
    assert body["messages"][0]["content"].startswith("Tags only\n\nContent rating: general")


@pytest.mark.parametrize("level", ["DEBUG", "INFO"])
def test_the_translator_is_logged_only_when_debugging(scene, draft, caplog, level):
    caplog.set_level(level, logger="app")
    draft()
    log = "\n".join(caplog.messages)
    for line in ("Image translator request=", "Image translator reply="):
        assert (line in log) == (level == "DEBUG")
    # The system prompt is long and always the same.
    assert "You write prompts for an image generator" not in log


def wait_for_queue(length):
    deadline = time.monotonic() + 10
    while len(illustration_service._queue) != length:
        assert time.monotonic() < deadline, "The queue never got that long"
        time.sleep(0.01)


def test_pictures_are_made_one_at_a_time_in_order():
    seen = []

    def make(number):
        with illustration_service.in_turn():
            seen.append(("start", number))
            time.sleep(0.01)
            seen.append(("end", number))

    threads = [threading.Thread(target=make, args=(number,), daemon=True) for number in range(4)]
    with illustration_service.in_turn():
        for number, thread in enumerate(threads):
            thread.start()
            wait_for_queue(number + 2)
        assert seen == []
    for thread in threads:
        thread.join(timeout=10)
    assert seen == [(step, number) for number in range(4) for step in ("start", "end")]


def test_the_built_in_instructions_give_the_rating_and_the_order():
    text = settings_service.TRANSLATOR_INSTRUCTIONS
    # As many as fit in Settings, where the player can edit them.
    assert len(text) <= 4000
    rules = ("Start with how many", "Right after the count", "Then, in this order: what they do")
    assert sorted(rules, key=text.index) == list(rules)
    ratings = ("general", "sensitive", "questionable", "explicit")
    assert all(f"rating:{name}" in text for name in ratings)
    assert "nude only if the text says so" in text
    assert "under 18 or has an unclear age, always write\n  rating:general" in text
    assert '"Usually wears:"' in text
    assert "Only literal, concrete visual tags" in text
    assert "For portraits, always use rating:general." in text
    assert "If there is a crowd" in text and "do not count them" in text
    assert "only if the rating rules above allow it" in " ".join(text.split())
    assert "fantasy" not in text
    examples = [line for line in text.splitlines() if line.startswith("Example: ")]
    assert len(examples) == 2
    assert all(clean_prompt(line) == line for line in examples)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("fog, harbour", "fog, harbour"),
        ("<think>A quay?</think>\n\nfog,\nharbour", "fog, harbour"),
        ("A quay?</think>fog", "fog"),
        ("<think>never finished", ""),
        ("```text\nfog\n```", "fog"),
        ("```fog, harbour```", "fog, harbour"),
        ('"fog, harbour"', "fog, harbour"),
        ('a sign reading "Inn"', 'a sign reading "Inn"'),
        ("**Prompt:** fog", "fog"),
        ("Image prompt: fog\n\n**Negative prompt:** blurry", "fog"),
        ("(fog:1.2), harbour", "(fog:1.2), harbour"),
        ("1girl, , fog,, Fog, harbour.,", "1girl, fog, harbour"),
        (", 1boy, 1girl. ", "1boy, 1girl"),
        ("...", ""),
        # Weights and brackets stay whole.
        ("(tag:1.2)", "(tag:1.2)"),
        ("(tag:1.2), (tag:1.2), tag.", "(tag:1.2), tag"),
        ("(fog, mist:1.2), fog, [a, b], {c, d}", "(fog, mist:1.2), fog, [a, b], {c, d}"),
        ("((fog, mist:1.1), quay:0.8), fog", "((fog, mist:1.1), quay:0.8), fog"),
        (r"saber \(fate\), fog, fog", r"saber \(fate\), fog"),
        (r"smile \(, fog, fog", r"smile \(, fog"),
        ("<lora:ink:0.8>, fog", "<lora:ink:0.8>, fog"),
        ("(fog, mist, fog", "(fog, mist, fog"),
        # One that is never closed does not break the others.
        ("(a, b:1.2), (a, c:1.1), (fog, d, d", "(a, b:1.2), (a, c:1.1), (fog, d"),
        ("(fog, (a, b:1.2), (a, c:1.1), d, d", "(fog, (a, b:1.2), (a, c:1.1), d"),
        ("fog), mist, mist", "fog), mist"),
        ("x" * 9000, "x" * MAX_PROMPT),
        ('"', ""),
    ],
)
def test_prompt_is_cleaned(raw, expected):
    assert clean_prompt(raw) == expected


def test_only_images_of_the_campaign_are_served(scene, settings, draw):
    image = draw()
    url = f"/api/campaigns/{scene.slug}/scene-images"
    folder = campaign_dir(settings, scene.slug) / "assets" / "scenes"
    unknown = "0" * 32 + ".png"
    (folder / unknown).write_bytes(PNG)
    assert scene.client.get(f"{url}/{unknown}").status_code == 404
    assert scene.client.get(f"{url}/campaign.db").status_code == 422
    assert scene.client.get(f"{url}/..%2F..%2Fcampaign.db").status_code in (404, 422)

    other = scene.client.post("/api/campaigns", json={"display_name": "Other"}).json()["slug"]
    address = f"/api/campaigns/{other}/scene-images/{image['filename']}"
    assert scene.client.get(address).status_code == 404

    (folder / image["filename"]).unlink()
    assert scene.client.get(f"{url}/{image['filename']}").status_code == 404


def test_images_need_a_session(scene, image_server, draw):
    image = draw()
    scene.client.cookies.clear()
    url = f"/api/campaigns/{scene.slug}"
    assert scene.client.get(f"{url}/scene-images/{image['filename']}").status_code == 401
    assert scene.client.post(f"{url}/turns/turn-0001/image-draft").status_code == 401
    assert len(image_server.requests) == 1


@pytest.mark.parametrize(
    "change", [{"image_provider": "disabled"}, {"image_model": ""}, {"llm_model": ""}]
)
def test_missing_settings_are_reported_before_anything_is_sent(
    scene, image_server, draft, change
):
    scene.client.patch("/api/settings", json=change)
    assert "Settings" in draft(status=409)["error"]["message"]
    assert scene.provider.requests == image_server.requests == []


def test_a_draft_discarded_while_it_waits_costs_nothing(
    scene, call, image_server, draft, paint
):
    draft()
    with ThreadPoolExecutor(1) as pool:
        with illustration_service.in_turn():
            sent = pool.submit(paint)
            wait_for_queue(2)
            call("DELETE", "/image-drafts/turn-0001", status=204)
        sent.result(timeout=10)
    assert image_server.requests == []
