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


def picture(data=PNG):
    return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(data).decode()}]})


@pytest.fixture
def scene(game, image_server):
    """A played turn, with images set up and a translator that answers."""
    game.answer("Mira's lantern lights the harbour.")
    game.play(text="I wave")
    changes = {"image_provider": "openrouter", "image_model": "some/image-model"}
    changes |= {"image_prompt_prefix": "score_9"}
    assert game.client.patch("/api/settings", json=changes).status_code == 200
    game.provider.reply = game.completion("foggy harbour, lantern light")
    game.provider.requests.clear()
    image_server.reply = picture()
    return game


@pytest.fixture
def draw(call):
    def send(turn_id="turn-0001", *, status=200):
        response = call("POST", f"/turns/{turn_id}/image", status=status)
        return response if status == 200 else response["error"]

    return send


@pytest.fixture
def files(game, settings):
    folder = campaign_dir(settings, game.slug) / "assets" / "scenes"
    return lambda: sorted(path.name for path in folder.glob("*"))


def test_turn_is_illustrated_and_the_image_served(scene, image_server, draw, files):
    before = scene.turns()[0]
    assert (before["image"], before["image_pending"]) == (None, False)
    image = draw()
    assert image["prompt"] == "foggy harbour, lantern light"
    assert scene.turns()[0] == before | {"image": image}
    assert files() == [image["filename"]]
    sent = json.loads(image_server.requests[0].content)
    assert sent["prompt"] == "score_9, foggy harbour, lantern light"

    response = scene.client.get(f"/api/campaigns/{scene.slug}/scene-images/{image['filename']}")
    assert (response.status_code, response.content) == (200, PNG)
    assert response.headers["content-type"] == "image/png"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"].startswith("private")


def test_image_is_replaced_and_kept_if_that_fails(scene, image_server, draw, files):
    draw()
    image_server.reply = picture(WEBP)
    image = draw()
    assert image["filename"].endswith(".webp")
    assert files() == [image["filename"]]

    image_server.reply = httpx.ConnectError("refused")
    assert draw(status=502)["code"] == "image_error"
    turn = scene.turns()[0]
    assert (turn["image"], turn["image_pending"]) == (image, False)
    assert files() == [image["filename"]]


def test_translator_failure_is_named_and_makes_no_image(scene, image_server, draw):
    for reply in (httpx.Response(401), scene.completion("<think>Hmm</think>")):
        scene.provider.reply = reply
        error = draw(status=502)
        assert error["code"] == "llm_error"
        assert error["message"].startswith("The image prompt could not be written")
    assert image_server.requests == []


@pytest.mark.parametrize(
    "change",
    [{"image_provider": "disabled"}, {"image_model": ""}, {"llm_model": ""}],
)
def test_missing_settings_are_reported_before_anything_is_sent(
    scene, image_server, draw, change
):
    scene.client.patch("/api/settings", json=change)
    assert "Settings" in draw(status=409)["message"]
    assert scene.provider.requests == image_server.requests == []


def test_only_completed_turns_can_be_illustrated(scene, image_server, draw):
    draw("turn-0009", status=404)
    scene.provider.reply = httpx.Response(400)
    scene.play("turn-0002")
    draw("turn-0002", status=404)
    assert image_server.requests == []


# --- While the image is made -------------------------------------------------


def test_turn_is_pending_and_a_double_click_is_refused(scene, image_server, draw):
    seen, errors = [], []

    def handle(_request):
        seen.append(scene.turns()[0]["image_pending"])
        # Resending the turn itself says the same.
        seen.append(scene.play().json()["image_pending"])
        errors.append(draw(status=409)["code"])
        return picture()

    image_server.handle = handle
    draw()
    assert (seen, errors) == ([True, True], ["image_in_progress"])
    assert scene.turns()[0]["image_pending"] is False


def test_playing_goes_on_meanwhile(scene, image_server, draw):
    def handle(_request):
        assert scene.play("turn-0002").status_code == 200
        return picture()

    image_server.handle = handle
    image = draw()
    assert [turn["image"] for turn in scene.turns()] == [image, None]


@pytest.mark.parametrize("action", ["undo", "regenerate", "delete"])
def test_image_of_a_turn_that_is_gone_is_dropped(
    scene, settings, call, image_server, draw, files, action
):
    def handle(_request):
        if action == "undo":
            call("POST", "/turns/turn-0001/undo", {}, status=204)
        elif action == "regenerate":
            call("POST", "/turns/turn-0001/regenerate", {"client_turn_id": "turn-0002"})
        else:
            call("DELETE", "", status=204)
        return picture()

    image_server.handle = handle
    draw(status=404)
    assert files() == []
    assert not list(settings.data_dir.rglob("*.png"))


# --- The queue ---------------------------------------------------------------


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


def test_a_failed_picture_lets_the_next_one_in(scene, image_server, draw):
    image_server.replies = [httpx.ConnectError("refused")]
    draw(status=502)
    assert not illustration_service._queue
    draw()


@pytest.mark.parametrize("kind", ["scene", "portrait"])
def test_scenes_and_portraits_wait_in_the_same_queue(scene, call, image_server, kind):
    body = {"name": "Mira", "class_name": "Bard", "abilities": ABILITIES}
    mira = call("POST", "/characters", body | {"visual_prompt": "red hair"}, status=201)
    paths = {"scene": "/turns/turn-0001/image", "portrait": f"/characters/{mira['id']}/avatar"}
    with ThreadPoolExecutor(1) as pool:
        with illustration_service.in_turn():
            sent = pool.submit(call, "POST", paths[kind])
            wait_for_queue(2)
            assert scene.provider.requests == image_server.requests == []
            assert scene.turns()[0]["image_pending"] is (kind == "scene")
            # Still refused at once instead of waiting too.
            assert call("POST", paths[kind], status=409)["error"]["code"] == "image_in_progress"
        sent.result(timeout=10)
    assert len(scene.provider.requests) == len(image_server.requests) == 1


def test_a_turn_undone_in_the_queue_costs_nothing(scene, call, image_server):
    with ThreadPoolExecutor(1) as pool:
        with illustration_service.in_turn():
            sent = pool.submit(call, "POST", "/turns/turn-0001/image", status=404)
            wait_for_queue(2)
            call("POST", "/turns/turn-0001/undo", {}, status=204)
        sent.result(timeout=10)
    assert scene.provider.requests == image_server.requests == []


# --- The prompt translator ---------------------------------------------------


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


def test_scenes_do_not_get_the_background_of_portraits(scene, call, draw):
    create(call, "Mira", "pc", "red hair")
    draw()
    assert "red hair" in scene.prompt()
    assert "fantasy" not in scene.prompt() and "background" not in scene.prompt()


def create(call, name, role, visual_prompt):
    body = {"name": name, "role": role, "class_name": "Bard", "abilities": ABILITIES}
    call("POST", "/characters", body | {"visual_prompt": visual_prompt}, status=201)


def test_translator_gets_the_scene_and_who_is_in_it(scene, call, draw):
    create(call, "Örjan", "pc", "red hair")
    create(call, "Captain Mira", "companion", "eyepatch")
    create(call, "Baron", "npc", "tall hat")
    create(call, "Lantern", "npc", "")
    call("POST", "/journal", {"text": "My secret"}, status=201)
    draw()
    (request,) = scene.provider.requests
    body = json.loads(request.content)
    assert "response_format" not in body
    system, user = (message["content"] for message in body["messages"])
    assert "image generator" in system
    assert "Player: I wave" in user
    # The same labels in the scene and the list, and no names to copy.
    assert "person B's lantern lights the harbour" in user
    assert "person A (the player): red hair" in user
    assert "person B: eyepatch" in user
    assert "Mira" not in user and "Örjan" not in user
    assert "tall hat" not in user
    assert "- Lantern" not in user
    assert "secret" not in user
    assert "BEFORE" not in user


def test_translator_gets_swedish_clothes_in_english(scene, call, draw):
    create(call, "Örjan", "pc", "kvinna, yllekjol")
    scene.answer("Örjan drar i yllekjolen.")
    scene.play("turn-0002")
    scene.provider.reply = scene.completion("1girl, wool skirt")
    draw("turn-0002")
    assert "woman A (the player): kvinna, wool skirt" in scene.prompt()
    assert "woman A drar i wool skirt." in scene.prompt()


def test_translator_gets_the_turn_before_but_no_later_ones_or_dice(scene, call, draw):
    create(call, "Mira", "companion", "eyepatch")
    messages = [
        {"speaker": "DM", "text": "A cave."},
        {"speaker": "DM", "type": "dice_check", "text": "Perception: 14"},
    ]
    scene.provider.reply = scene.completion(json.dumps({"messages": messages}))
    scene.play("turn-0002", text="I enter")
    scene.answer("A dragon!")
    scene.play("turn-0003", text="I run")
    scene.provider.reply = scene.completion("cave")
    draw("turn-0002")
    before, drawn = scene.prompt().split("THE SCENE TO DRAW")
    assert "lantern" in before
    assert "A cave." in drawn
    assert "Perception" not in drawn
    assert "dragon" not in before + drawn
    # Mira was only there the turn before.
    assert "eyepatch" not in drawn


def test_translator_can_be_another_server(scene, draw):
    changes = {"prompt_translator_provider": "custom", "prompt_translator_model": "local"}
    changes |= {"custom_base_url": "http://localhost:11434/v1"}
    changes |= {"prompt_translator_instructions": "Tags only"}
    scene.client.patch("/api/settings", json=changes)
    draw()
    (request,) = scene.provider.requests
    assert request.url.host == "localhost"
    assert "authorization" not in request.headers
    body = json.loads(request.content)
    assert body["model"] == "local"
    assert body["messages"][0]["content"].startswith("Tags only\n\nContent rating: general")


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


# --- LoRAs and structured replies --------------------------------------------


def add_lora(call, name, role, visual_prompt):
    body = {"name": name, "role": role, "class_name": "Bard", "abilities": ABILITIES}
    body |= {"visual_prompt": visual_prompt, "lora_name": "elara_v1.safetensors"}
    call("POST", "/characters", body | {"lora_trigger": "elara_char"}, status=201)


@pytest.mark.parametrize("appearance", ["silver hair", ""])
def test_a_lora_asks_for_a_structured_reply(scene, call, draw, appearance):
    add_lora(call, "Mira", "companion", appearance)
    reply = {
        "count": "1girl",
        "rating": "explicit",
        "scene": {"place": "harbour"},
        "characters": [{"id": "person A", "action": "holding lantern"}],
    }
    scene.provider.reply = scene.completion(json.dumps(reply))
    expected = ["1girl", "rating:general", appearance, "holding lantern", "harbour"]
    assert draw()["prompt"] == ", ".join(filter(None, expected))
    request = scene.prompt()
    assert '"characters"' in request and f"person A: {appearance or 'no appearance'}" in request
    assert '"clothing"' in request and "clothing is never empty" in request
    # The translator never learns of the files.
    assert "elara" not in scene.provider.requests[-1].content.decode()


def test_a_line_of_tags_still_works_with_a_lora(scene, call, draw):
    add_lora(call, "Mira", "companion", "silver hair")
    assert draw()["prompt"] == "foggy harbour, lantern light"


def test_broken_json_makes_no_image(scene, call, image_server, draw):
    add_lora(call, "Mira", "companion", "silver hair")
    scene.provider.reply = scene.completion('{"count": "1girl", "charac')
    assert draw(status=502)["code"] == "llm_error"
    assert image_server.requests == []


def test_a_lora_outside_the_scene_changes_nothing(scene, call, draw):
    add_lora(call, "Baron", "npc", "tall hat")
    create(call, "Mira", "companion", "eyepatch")
    draw()
    assert "Reply with the image prompt only." in scene.prompt()
    assert '"characters"' not in scene.prompt()


def use_comfyui(scene, image_server, lora_list):
    """Draw with ComfyUI, which has the given reply for its list of LoRAs."""
    changes = {"image_provider": "comfyui", "comfyui_base_url": "http://gpu:8188"}
    assert scene.client.patch("/api/settings", json=changes).status_code == 200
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
    reply = {"count": "1girl", "characters": [{"id": "person A", "action": "waving"}]}
    scene.provider.reply = scene.completion(json.dumps(reply))


def queued_nodes(image_server):
    (request,) = [item for item in image_server.requests if item.url.path == "/prompt"]
    return json.loads(request.content)["prompt"]


def test_a_lora_that_comfyui_has_is_loaded(scene, call, image_server, draw):
    add_lora(call, "Mira", "companion", "silver hair")
    use_comfyui(scene, image_server, httpx.Response(200, json=["elara_v1.safetensors"]))
    image = draw()
    assert image["prompt"] == "1girl, rating:general, elara_char, silver hair, waving"
    assert image["note"] is None
    nodes = queued_nodes(image_server)
    assert nodes["8"]["inputs"]["lora_name"] == "elara_v1.safetensors"
    assert nodes["5"]["inputs"]["model"] == ["8", 0]
    assert "elara_char" in nodes["2"]["inputs"]["text"]


def test_two_people_are_drawn_in_parts_of_their_own(scene, call, image_server, draw):
    add_lora(call, "Mira", "companion", "silver hair, blue eyes")
    create(call, "Örjan", "pc", "black hair, blue eyes")
    use_comfyui(scene, image_server, httpx.Response(200, json=["elara_v1.safetensors"]))
    reply = {
        "count": "1girl, 1boy",
        "scene": {"place": "harbour"},
        "characters": [
            {"id": "person B", "clothing": "clothed", "action": "waving"},
            {"id": "person A", "clothing": "clothed", "action": "waving"},
        ],
    }
    scene.provider.reply = scene.completion(json.dumps(reply))
    image = draw()
    # The stored prompt is still one line.
    assert image["prompt"].startswith("1girl, 1boy, rating:general, black hair")
    nodes = queued_nodes(image_server)
    texts = [n["inputs"]["text"] for n in nodes.values() if n["class_type"] == "CLIPTextEncode"]
    # Both keep the tags that they share.
    assert texts[0] == "score_9, 1girl, 1boy, rating:general, harbour"
    assert texts[2:] == [
        "black hair, blue eyes, clothed, waving",
        "elara_char, silver hair, blue eyes, clothed, waving",
    ]
    classes = [node["class_type"] for node in nodes.values()]
    assert classes.count("ConditioningSetArea") == classes.count("ConditioningCombine") == 2


def test_two_who_touch_in_an_explicit_scene_share_one_prompt(scene, call, image_server, draw):
    changes = {"content_rating": "explicit"}
    assert scene.client.patch(f"/api/campaigns/{scene.slug}", json=changes).status_code == 200
    add_lora(call, "Mira", "companion", "silver hair")
    create(call, "Örjan", "pc", "black hair")
    use_comfyui(scene, image_server, httpx.Response(200, json=["elara_v1.safetensors"]))
    reply = {
        "count": "1girl, 1boy",
        "rating": "explicit",
        "scene": {"place": "harbour", "background": "none"},
        "characters": [
            {"id": "person A", "action": "kissing"},
            {"id": "person B", "action": "embracing"},
        ],
    }
    scene.provider.reply = scene.completion(json.dumps(reply))
    image = draw()
    assert "none" not in image["prompt"]
    nodes = queued_nodes(image_server)
    assert nodes["2"]["inputs"]["text"] == f"score_9, {image['prompt']}"
    classes = [node["class_type"] for node in nodes.values()]
    assert "ConditioningSetArea" not in classes and classes.count("LoraLoader") == 1


def test_one_person_is_drawn_with_the_single_prompt(scene, call, image_server, draw):
    add_lora(call, "Mira", "companion", "silver hair")
    use_comfyui(scene, image_server, httpx.Response(200, json=["elara_v1.safetensors"]))
    image = draw()
    nodes = queued_nodes(image_server)
    assert nodes["2"]["inputs"]["text"] == f"score_9, {image['prompt']}"
    assert not {node["class_type"] for node in nodes.values()} & {
        "ConditioningSetArea",
        "ConditioningCombine",
    }


@pytest.mark.parametrize(
    ("lora_list", "noted"),
    [
        (httpx.Response(200, json=["other.safetensors"]), True),
        (httpx.Response(200, json=[]), True),
        (httpx.Response(500), False),
    ],
)
def test_without_the_lora_the_appearance_is_used(
    scene, call, image_server, draw, lora_list, noted
):
    add_lora(call, "Mira", "companion", "silver hair")
    use_comfyui(scene, image_server, lora_list)
    image = draw()
    assert image["prompt"] == "1girl, rating:general, silver hair, waving"
    assert ("elara_v1.safetensors" in (image["note"] or "")) is noted
    assert "LoraLoader" not in {node["class_type"] for node in queued_nodes(image_server).values()}


def test_loras_are_not_listed_unless_someone_has_one(scene, call, image_server, draw):
    create(call, "Mira", "companion", "eyepatch")
    use_comfyui(scene, image_server, httpx.Response(500))
    scene.provider.reply = scene.completion("harbour")
    draw()
    assert "/models/loras" not in [item.url.path for item in image_server.requests]


def test_four_people_are_painted_one_by_one(scene, call, image_server, draw):
    add_lora(call, "Mira", "companion", "woman, silver hair")
    for name in ("Örjan", "Brom", "Tova"):
        create(call, name, "pc", f"look of {name}")
    use_comfyui(scene, image_server, httpx.Response(200, json=["elara_v1.safetensors"]))
    people = [{"id": label, "action": "waving, reacting"} for label in ("woman A", "b", "c", "d")]
    reply = {"count": "4girls", "scene": {"place": "harbour"}, "characters": people}
    scene.provider.reply = scene.completion(json.dumps(reply))
    image = draw()
    assert "reacting" not in image["prompt"]
    assert "six at most" in scene.prompt()
    nodes = queued_nodes(image_server)
    classes = [node["class_type"] for node in nodes.values()]
    assert classes.count("ImageCompositeMasked") == 4 and classes.count("LoraLoader") == 1
    texts = [n["inputs"]["text"] for n in nodes.values() if n["class_type"] == "CLIPTextEncode"]
    assert not any("reacting" in text for text in texts)
    (detail,) = [text for text in texts if "elara_char" in text]
    assert detail.startswith("score_9, ") and "4girls" not in detail


def three_with_a_lora(scene, call, *replies):
    """A translator that answers with the given people, one reply at a time."""
    add_lora(call, "Mira", "companion", "silver hair")
    for name, look in (("Örjan", "black hair"), ("Brom", "red beard")):
        create(call, name, "pc", look)
    scene.provider.replies = [
        scene.completion(
            json.dumps({"characters": [{"id": name, "action": "waving"} for name in names]})
        )
        for names in replies
    ]


def test_the_translator_is_asked_again_for_people_it_left_out(scene, call, draw):
    three_with_a_lora(scene, call, ["person A"], ["person A", "person B", "person C"])
    image = draw()
    assert image["note"] is None and "red beard" in image["prompt"]
    first, second = (json.loads(r.content)["messages"] for r in scene.provider.requests)
    assert "ACTIVE CAST (3): " in first[1]["content"]
    assert second[:2] == first and second[-1]["content"].startswith("You left out person ")


def test_the_player_is_told_if_people_are_still_missing(scene, call, draw):
    three_with_a_lora(scene, call, ["person A"], ["person A"])
    assert "left 2 of the people" in draw()["note"]
    assert len(scene.provider.requests) == 2


def turn_of(scene, *messages, text="I drink"):
    scene.provider.reply = scene.completion(json.dumps({"messages": list(messages)}))
    scene.play("turn-0002", text=text)
    scene.provider.requests.clear()


def test_someone_only_talked_of_is_not_drawn(scene, call, draw):
    add_lora(call, "Mira", "companion", "silver hair")
    create(call, "Drake", "npc", "chest tattoos")
    line = {"speaker": "Mira", "type": "character", "text": "Drake will be angry."}
    turn_of(scene, line, text='I laugh. "Drake can wait."')
    people = [{"id": name, "action": "drinking"} for name in ("person A", "person B")]
    reply = {"count": "2others", "characters": people}
    scene.provider.reply = scene.completion(json.dumps(reply))
    image = draw("turn-0002")
    assert "chest tattoos" not in image["prompt"] and image["prompt"].startswith("1other,")
    asked = scene.prompt()
    assert "ONLY TALKED ABOUT, NOT IN THE PICTURE: person" in asked
    assert "chest tattoos" not in asked and "ACTIVE CAST" not in asked
    assert image["note"] is None and len(scene.provider.requests) == 1


def test_someone_silent_from_the_turn_before_is_still_there(scene, call, draw):
    create(call, "Drake", "npc", "chest tattoos")
    scene.answer("Drake sits down.")
    scene.play("turn-0002")
    line = {"speaker": "DM", "type": "narration", "text": "Rain."}
    scene.provider.reply = scene.completion(json.dumps({"messages": [line]}))
    scene.play("turn-0003", text='"Drake, listen."')
    scene.provider.reply = scene.completion("rain")
    draw("turn-0003")
    assert "chest tattoos" in scene.prompt() and "ONLY TALKED" not in scene.prompt()


@pytest.mark.parametrize(
    ("narration", "bath"),
    [("The water of the pool is warm.", True), ('"Since the bathhouse," echoes.', False)],
)
def test_a_bath_leaves_out_the_usual_gear(scene, call, draw, narration, bath):
    add_lora(call, "Mira", "companion", "silver hair. Usually wears: iron armor.")
    turn_of(scene, {"speaker": "DM", "type": "narration", "text": f"Mira. {narration}"})
    person = {"id": "person A", "clothing": "iron armor", "action": "sitting"}
    scene.provider.reply = scene.completion(json.dumps({"characters": [person]}))
    image = draw("turn-0002")
    assert ("armor" in image["prompt"]) is not bath
    assert ("clothed" in image["prompt"]) is bath
    assert ("BATH SCENE" in scene.prompt()) is bath
    assert ("Usually wears: iron" in scene.prompt()) is not bath


def test_ooc_notes_are_kept_from_the_translator(scene, call, draw):
    create(call, "Brom", "companion", "red beard")
    scene.answer("Mira pours wine. (OOC: raise Brom (the dwarf) a little)")
    scene.play("turn-0002", text='I laugh. "Cheers!"[OOC: Brom should like us more, +2]')
    scene.provider.requests.clear()
    scene.provider.reply = scene.completion("harbour")
    draw("turn-0002")
    asked = scene.prompt()
    assert "Cheers!" in asked and "Mira pours wine." in asked
    assert not any(word in asked for word in ("OOC", "Brom", "red beard", "like us more"))


@pytest.mark.parametrize("level", ["DEBUG", "INFO"])
def test_the_translator_and_its_retry_are_logged_only_when_debugging(
    scene, call, draw, caplog, level
):
    three_with_a_lora(scene, call, ["person A"], ["person A", "person B", "person C"])
    caplog.set_level(level, logger="app")
    draw()
    log = "\n".join(caplog.messages)
    for line in (
        "Image translator request=",
        "ACTIVE CAST (3)",
        "Image translator reply=",
        "Image cast retry, as the reply left out",
        "Image cast retry is used",
    ):
        assert (line in log) == (level == "DEBUG")
    # The system prompt is long and always the same.
    assert "You write prompts for an image generator" not in log


# --- Serving -----------------------------------------------------------------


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
    assert scene.client.post(f"{url}/turns/turn-0001/image").status_code == 401
    assert len(image_server.requests) == 1
