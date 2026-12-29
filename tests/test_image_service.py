from __future__ import annotations

import base64
import json

import httpx
import pytest

from app.errors import ImageError
from app.services import comfyui_workflow, image_service
from app.services.image_cast import (
    COLUMNS,
    GRID_SIX,
    ROW_FIVE,
    ROW_FOUR,
    SIDE_BY_SIDE,
    STACKED,
    Lora,
    RegionalPrompt,
    Zone,
)
from app.services.settings_service import OPENROUTER_BASE_URL, ImageConnection, ImageOptions

KEY = "sk-image-supersecret-abcd"
PNG = b"\x89PNG\r\n\x1a\n" + b"pixels"
OPENROUTER = ImageConnection("openrouter", OPENROUTER_BASE_URL, KEY)
LOCAL = ImageConnection("custom", "http://localhost:8080/v1", KEY)
COMFYUI = ImageConnection("comfyui", "http://localhost:8188", None)


def options(**changes):
    values = {"model": "m", "size": "", "prompt_prefix": "", "negative_prompt": "blurry"}
    workflow = comfyui_workflow.parse(comfyui_workflow.DEFAULT_WORKFLOW)
    return ImageOptions(**{**values, "workflow": workflow, **changes})


def encoded(data=PNG):
    return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(data).decode()}]})


def linked(url):
    return httpx.Response(200, json={"data": [{"url": url}]})


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """Time passes only when the app sleeps."""
    now = [0]
    monkeypatch.setattr(image_service.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(
        image_service.time, "sleep", lambda delay: now.__setitem__(0, now[0] + delay)
    )
    return now


def fails(connection, **changes) -> str:
    with pytest.raises(ImageError) as caught:
        image_service.generate_image(connection, options(**changes), "a harbour")
    assert KEY not in caught.value.message
    return caught.value.message


# --- OpenAI-compatible APIs --------------------------------------------------


@pytest.mark.parametrize("connection", [OPENROUTER, LOCAL])
def test_image_is_requested_and_decoded(image_server, connection):
    image_server.reply = encoded()
    changed = options(size="1024x768", prompt_prefix="score_9")
    assert image_service.generate_image(connection, changed, "a harbour") == PNG
    (request,) = image_server.requests
    assert str(request.url) == f"{connection.base_url}/images/generations"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert json.loads(request.content) == {
        "model": "m",
        "prompt": "score_9, a harbour",
        "n": 1,
        "size": "1024x768",
    }


def test_size_is_left_out_unless_chosen(image_server):
    image_server.reply = encoded()
    image_service.generate_image(OPENROUTER, options(), "a harbour")
    assert "size" not in json.loads(image_server.requests[0].content)


@pytest.mark.parametrize("url", ["http://localhost:8080/files/a.png", "/files/a.png"])
def test_image_is_fetched_from_the_same_server(image_server, url):
    image_server.replies = [linked(url), httpx.Response(200, content=PNG)]
    assert image_service.generate_image(LOCAL, options(), "a harbour") == PNG
    assert str(image_server.requests[1].url) == "http://localhost:8080/files/a.png"


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:9000/a.png",
        "https://localhost:8080/a.png",
        "http://169.254.169.254/latest/meta-data",
        "http://localhost:8080@evil.example/a.png",
        "//evil.example/a.png",
        "file:///etc/passwd",
        "http://[bad/a.png",
    ],
)
def test_images_on_other_servers_are_not_fetched(image_server, url):
    image_server.reply = linked(url)
    fails(LOCAL)
    assert len(image_server.requests) == 1


@pytest.mark.parametrize(
    "reply",
    [
        httpx.ConnectError("refused"),
        httpx.Response(302, headers={"Location": "http://evil.example/"}),
        httpx.Response(400, text=KEY),
        httpx.Response(401, text=KEY),
        httpx.Response(429),
        httpx.Response(503),
        httpx.Response(200, text="<html>"),
        httpx.Response(200, json=[]),
        httpx.Response(200, json={"data": []}),
        httpx.Response(200, json={"data": [None]}),
        httpx.Response(200, json={"data": [{}]}),
        httpx.Response(200, json={"data": [{"b64_json": "not base64!"}]}),
        encoded(b"<svg></svg>"),
    ],
)
def test_failures_are_clean_errors_and_never_retried(image_server, reply):
    image_server.reply = reply
    fails(LOCAL)
    assert len(image_server.requests) == 1


def test_offline_and_slow_servers_are_told_apart(image_server):
    image_server.replies = [httpx.ConnectTimeout("asleep"), httpx.ReadTimeout("slow")]
    assert "Is it running" in fails(LOCAL)
    assert "too long" in fails(LOCAL)


# --- Shared ------------------------------------------------------------------


def test_oversized_replies_are_refused(image_server, monkeypatch):
    monkeypatch.setattr(image_service, "MAX_IMAGE_BYTES", len(PNG) - 1)
    image_server.replies = [encoded(), linked("/a.png"), httpx.Response(200, content=PNG)]
    assert "usable" in fails(LOCAL)
    assert "too much" in fails(LOCAL)


@pytest.mark.parametrize(
    ("prefix", "expected"),
    [("", "x"), ("score_9", "score_9, x"), ("score_9,", "score_9, x"), ("Oil.", "Oil. x")],
)
def test_prefix_is_joined_cleanly(prefix, expected):
    assert image_service.with_prefix(prefix, "x") == expected


def test_real_client_does_not_follow_redirects():
    with image_service._client(image_service.IMAGE_TIMEOUT) as client:
        assert client.follow_redirects is False
        assert client.timeout.connect == 5


# --- ComfyUI -----------------------------------------------------------------

PROMPT_ID = "0f5c2f3e-1111-4222-8333-444455556666"
SAVED = {"filename": "a b.png", "subfolder": "rpg", "type": "output"}
PREVIEW = {"filename": "p.png", "subfolder": "", "type": "temp"}


def queued(prompt_id=PROMPT_ID):
    return httpx.Response(200, json={"prompt_id": prompt_id, "number": 1, "node_errors": {}})


def finished(outputs, status="success"):
    entry = {"outputs": outputs, "status": {"status_str": status, "completed": True}}
    return httpx.Response(200, json={PROMPT_ID: entry})


def waiting():
    return httpx.Response(200, json={})


def image(data=PNG):
    return httpx.Response(200, content=data)


def test_workflow_is_queued_polled_and_fetched(image_server, clock):
    outputs = {"3": {"text": ["hi"]}, "8": {"images": [PREVIEW]}, "9": {"images": [SAVED]}}
    image_server.replies = [queued(), waiting(), waiting(), finished(outputs), image()]
    changed = options(size="832x1216", prompt_prefix="score_9", model="cyberpony.safetensors")
    assert image_service.generate_image(COMFYUI, changed, 'a "harbour"') == PNG
    assert clock == [2]

    first, *polls, last = image_server.requests
    assert (first.method, str(first.url)) == ("POST", f"{COMFYUI.base_url}/prompt")
    assert {str(poll.url) for poll in polls} == {f"{COMFYUI.base_url}/history/{PROMPT_ID}"}
    assert last.url.path == "/view"
    # The saved image is preferred to the preview.
    assert dict(last.url.params) == SAVED

    nodes = json.loads(first.content)["prompt"]
    assert nodes["1"]["inputs"]["ckpt_name"] == "cyberpony.safetensors"
    assert nodes["2"]["inputs"]["text"] == 'score_9, a "harbour"'
    assert nodes["3"]["inputs"]["text"] == "blurry"
    assert (nodes["4"]["inputs"]["width"], nodes["4"]["inputs"]["height"]) == (832, 1216)
    assert isinstance(nodes["5"]["inputs"]["seed"], int)


@pytest.mark.parametrize(("count", "strength"), [(1, 0.5), (6, 0.375)])
def test_loras_are_chained_after_the_checkpoint(count, strength):
    workflow = options().workflow
    loras = [Lora(f"%seed%{n}.safetensors", None, 0.5) for n in range(count)]
    nodes = comfyui_workflow.add_loras(workflow, loras)
    # The stored workflow is left as it was.
    assert workflow == options().workflow

    added = [str(8 + n) for n in range(count)]
    assert list(nodes) == [*workflow, *added]
    for source, node_id, lora in zip(["1", *added], added, loras, strict=False):
        assert nodes[node_id] == {
            "class_type": "LoraLoader",
            "inputs": {
                "model": [source, 0],
                "clip": [source, 1],
                "lora_name": lora.name,
                "strength_model": strength,
                "strength_clip": strength,
            },
        }
    assert nodes["5"]["inputs"]["model"] == [added[-1], 0]
    assert nodes["2"]["inputs"]["clip"] == nodes["3"]["inputs"]["clip"] == [added[-1], 1]
    assert nodes["6"] == workflow["6"]


def test_two_loras_keep_their_balance_at_lower_weights():
    loras = [Lora("a.safetensors", None, 0.8), Lora("b.safetensors", None, 1.0)]
    nodes = comfyui_workflow.add_loras(options().workflow, loras)
    for node_id, weight in (("8", 0.6), ("9", 0.75)):
        inputs = nodes[node_id]["inputs"]
        assert (inputs["strength_model"], inputs["strength_clip"]) == (weight, weight)


def test_without_loras_the_workflow_is_the_same():
    workflow = options().workflow
    assert comfyui_workflow.add_loras(workflow, []) is workflow


def test_loras_need_one_checkpoint_loader_whose_model_and_clip_are_used():
    workflow = options().workflow
    assert comfyui_workflow.supports_loras(workflow)
    assert not comfyui_workflow.supports_loras({**workflow, "8": workflow["1"]})
    others = {key: node for key, node in workflow.items() if key != "1"}
    assert not comfyui_workflow.supports_loras(others)
    assert not comfyui_workflow.supports_loras({"1": workflow["1"], "5": workflow["5"]})


def test_loras_are_sent_with_the_workflow(image_server):
    image_server.replies = [queued(), finished({"7": {"images": [PREVIEW]}}), image()]
    loras = [Lora("%seed%.safetensors", "elara_char", 0.7)]
    image_service.generate_image(COMFYUI, options(), "a harbour", loras)
    nodes = json.loads(image_server.requests[0].content)["prompt"]
    # Not taken for a placeholder.
    assert nodes["8"]["inputs"]["lora_name"] == "%seed%.safetensors"


def sent_nodes(image_server, prompt, loras=(), **changes):
    image_server.requests.clear()
    image_server.replies = [queued(), finished({"7": {"images": [PREVIEW]}}), image()]
    image_service.generate_image(COMFYUI, options(**changes), "flat", loras, prompt)
    return json.loads(image_server.requests[0].content)["prompt"]


def split(boxes):
    zones = tuple(Zone(f"person {number}", *box) for number, box in enumerate(boxes))
    return RegionalPrompt("base", zones)


@pytest.mark.parametrize(
    ("boxes", "areas"),
    [
        (SIDE_BY_SIDE, [(0, 0, 672, 832), (544, 0, 672, 832)]),
        (STACKED, [(0, 0, 1216, 480), (0, 352, 1216, 480)]),
        (COLUMNS, [(0, 0, 424, 832), (392, 0, 432, 832), (792, 0, 424, 832)]),
    ],
)
def test_each_zone_is_combined_with_the_base_in_its_area(image_server, boxes, areas):
    loras = [Lora("a.safetensors", None, 0.8), Lora("b.safetensors", None, 0.8)]
    nodes = sent_nodes(image_server, split(boxes), loras, prompt_prefix="score_9")
    by_class = {}
    for node_id, node in nodes.items():
        by_class.setdefault(node["class_type"], []).append((node_id, node["inputs"]))
    assert nodes["2"]["inputs"]["text"] == "score_9, base"
    assert nodes["3"]["inputs"]["text"] == f"blurry, {image_service.REGIONAL_NEGATIVE}"

    combined = ["2", 0]
    set_areas = by_class["ConditioningSetArea"]
    combines = by_class["ConditioningCombine"]
    assert len(set_areas) == len(combines) == len(areas)
    for number, ((area_id, area), (combine_id, combine)) in enumerate(
        zip(set_areas, combines, strict=True)
    ):
        assert tuple(area[key] for key in ("x", "y", "width", "height")) == areas[number]
        assert area["strength"] == 1.0
        assert nodes[area["conditioning"][0]]["inputs"]["text"] == f"person {number}"
        assert combine == {"conditioning_1": combined, "conditioning_2": [area_id, 0]}
        combined = [combine_id, 0]
    assert nodes["5"]["inputs"]["positive"] == combined
    assert nodes["5"]["inputs"]["negative"] == ["3", 0]

    # Every text node gets both LoRAs, through the CLIP of the last one.
    last = by_class["LoraLoader"][-1][0]
    encoders = by_class["CLIPTextEncode"]
    assert len(encoders) == 2 + len(areas)
    assert all(inputs["clip"] == [last, 1] for _, inputs in encoders)
    assert nodes["5"]["inputs"]["model"] == [last, 0]


@pytest.mark.parametrize(("width", "height"), [(1000, 1001), (100, 100), (1024, 1024)])
def test_areas_stay_inside_any_size(width, height):
    workflow = options().workflow
    zones = split([*SIDE_BY_SIDE, *STACKED, *COLUMNS]).zones
    nodes = comfyui_workflow.add_regions(workflow, "2", zones, width, height)
    areas = [n["inputs"] for n in nodes.values() if n["class_type"] == "ConditioningSetArea"]
    for area in areas:
        for start, length, size in (("x", "width", width), ("y", "height", height)):
            assert area[start] % 8 == 0 and area[length] % 8 == 0
            assert area[length] >= 64 and 0 <= area[start] <= size - area[length]
    assert workflow == options().workflow


def changed_workflow(change):
    workflow = options().workflow
    if change == "second pass":
        workflow["8"] = {"class_type": "KSampler", "inputs": {"positive": ["2", 0]}}
    elif change == "fixed size":
        workflow["4"]["inputs"].update(width=1024, height=1024)
    elif change == "two prompts":
        workflow["8"] = workflow["2"]
    elif change == "other node between":
        workflow["8"] = {"class_type": "FluxGuidance", "inputs": {"conditioning": ["2", 0]}}
        workflow["5"]["inputs"]["positive"] = ["8", 0]
    return workflow


@pytest.mark.parametrize(
    "change", ["second pass", "fixed size", "two prompts", "other node between"]
)
def test_an_unclear_workflow_keeps_the_single_prompt(image_server, change):
    workflow = changed_workflow(change)
    nodes = sent_nodes(image_server, split(SIDE_BY_SIDE), workflow=workflow)
    assert nodes.keys() == workflow.keys()
    assert nodes["2"]["inputs"]["text"] == "flat"


@pytest.mark.parametrize(
    ("size", "boxes", "used"),
    [
        ("832x1216", COLUMNS, (1216, 832)),
        ("1024x1024", COLUMNS, (1216, 832)),
        ("1344x768", COLUMNS, (1344, 768)),
        ("832x1216", SIDE_BY_SIDE, (832, 1216)),
    ],
)
def test_three_get_a_wide_picture(image_server, size, boxes, used):
    latent = sent_nodes(image_server, split(boxes), size=size)["4"]["inputs"]
    assert (latent["width"], latent["height"]) == used


def test_other_servers_get_the_single_prompt(image_server):
    image_server.reply = encoded()
    image_service.generate_image(OPENROUTER, options(), "flat", (), split(SIDE_BY_SIDE))
    assert json.loads(image_server.requests[0].content)["prompt"] == "flat"


def test_loras_are_listed(image_server):
    image_server.reply = httpx.Response(200, json=["a.safetensors", "b\\c.safetensors"])
    assert image_service.list_loras(COMFYUI) == ["a.safetensors", "b\\c.safetensors"]
    assert str(image_server.requests[0].url) == f"{COMFYUI.base_url}/models/loras"


@pytest.mark.parametrize("reply", [httpx.Response(404), httpx.Response(200, json={"a": 1})])
def test_a_bad_lora_list_is_an_error(image_server, reply):
    image_server.reply = reply
    with pytest.raises(ImageError):
        image_service.list_loras(COMFYUI)


@pytest.mark.parametrize("level", ["DEBUG", "INFO"])
def test_prompts_are_logged_before_they_are_sent_only_when_debugging(
    image_server, caplog, level
):
    caplog.set_level(level, logger="app")
    # Logged even if ComfyUI then refuses them.
    image_server.reply = httpx.Response(400)
    fails(COMFYUI, prompt_prefix="score_9")
    line = "ComfyUI final_prompt='score_9, a harbour' negative_prompt='blurry'"
    assert (line in caplog.messages) == (level == "DEBUG")


def test_default_workflow_has_a_size_and_uses_the_preview(image_server):
    image_server.replies = [queued(), finished({"7": {"images": [PREVIEW]}}), image()]
    assert image_service.generate_image(COMFYUI, options(), "a harbour") == PNG
    size = json.loads(image_server.requests[0].content)["prompt"]["4"]["inputs"]
    assert (size["width"], size["height"]) == (1216, 832)
    assert dict(image_server.requests[-1].url.params) == PREVIEW


def test_default_workflow_only_links_to_nodes_it_has():
    nodes = options().workflow
    links = [
        value[0]
        for node in nodes.values()
        for value in node["inputs"].values()
        if isinstance(value, list)
    ]
    assert links and set(links) <= nodes.keys()


@pytest.mark.parametrize("queue_status", [200, 500])
def test_waiting_ends_and_the_workflow_leaves_the_queue(image_server, queue_status):
    def handle(request):
        image_server.requests.append(request)
        if request.url.path == "/queue":
            return httpx.Response(queue_status)
        return queued() if request.url.path == "/prompt" else waiting()

    image_server.handle = handle
    assert "too long" in fails(COMFYUI)
    assert json.loads(image_server.requests[-1].content) == {"delete": [PROMPT_ID]}
    assert len(image_server.requests) == image_service.COMFYUI_MAX_WAIT + 2


@pytest.mark.parametrize(
    ("replies", "message"),
    [
        ([httpx.Response(400, json={"node_errors": KEY})], "did not accept"),
        ([httpx.ConnectError("refused")], "Is it running"),
        ([queued("../view")], "unexpected"),
        ([queued(None)], "unexpected"),
        ([httpx.Response(200, json=[])], "unexpected"),
        ([queued(), httpx.Response(500)], "status 500"),
        ([queued(), finished({}, status="error")], "could not finish"),
        ([queued(), finished({})], "made no image"),
        ([queued(), finished(None)], "made no image"),
        ([queued(), finished({"1": {"images": [{"filename": 1}]}})], "made no image"),
        ([queued(), finished({"1": {"images": [SAVED]}}), httpx.Response(404)], "not find"),
        ([queued(), finished({"1": {"images": [SAVED]}}), image(b"GIF89a")], "usable"),
    ],
)
def test_comfyui_failures_are_clean_errors(image_server, replies, message):
    image_server.replies = replies.copy()
    assert message in fails(COMFYUI)
    assert len(image_server.requests) == len(replies)


# --- Four to six people: painted again one by one ----------------------------


def crowd(count):
    grid = {4: ROW_FOUR, 5: ROW_FIVE, 6: GRID_SIX}[count]
    zones = tuple(
        Zone(
            f"coarse {n}",
            *box,
            detail=f"detail {n}",
            lora=Lora(f"{n}.safetensors", None, 0.8) if n else None,
        )
        for n, box in enumerate(grid)
    )
    return RegionalPrompt("base", zones)


def of_class(nodes, class_type):
    found = {key: node for key, node in nodes.items() if node["class_type"] == class_type}
    return [(key, node["inputs"]) for key, node in found.items()]


def links(nodes):
    return [
        value
        for node in nodes.values()
        for value in node["inputs"].values()
        if isinstance(value, list)
    ]


@pytest.mark.parametrize("count", [4, 5, 6])
def test_each_of_many_is_painted_again_with_their_own_lora(image_server, count):
    prompt = crowd(count)
    loras = [zone.lora for zone in prompt.zones if zone.lora]
    # The size in the settings does not apply.
    nodes = sent_nodes(image_server, prompt, loras, size="832x1216", prompt_prefix="score_9")
    assert all(link[0] in nodes for link in links(nodes))
    latent = nodes["4"]["inputs"]
    size = (1344, 1024) if count == 6 else (1536, 896)
    assert (latent["width"], latent["height"]) == size

    # The first step has the areas, and no LoRA.
    assert nodes["5"]["inputs"]["model"] == ["1", 0]
    assert nodes["5"]["inputs"]["denoise"] == 1
    assert nodes["2"]["inputs"] == {"clip": ["1", 1], "text": "score_9, base"}
    assert len(of_class(nodes, "ConditioningSetArea")) == count

    samplers = of_class(nodes, "KSampler")[1:]
    composites = of_class(nodes, "ImageCompositeMasked")
    assert len(samplers) == len(composites) == len(of_class(nodes, "ImageCrop")) == count
    assert len(of_class(nodes, "LoraLoader")) == count - 1
    before = ["6", 0]
    for number, ((_, sampler), (composite_id, composite)) in enumerate(
        zip(samplers, composites, strict=True)
    ):
        assert (sampler["denoise"], sampler["steps"]) == (0.55, 15)
        assert sampler["seed"] == nodes["5"]["inputs"]["seed"] + number + 1
        text = nodes[sampler["positive"][0]]["inputs"]
        assert text["text"] == f"score_9, detail {number}"
        negative = nodes[sampler["negative"][0]]["inputs"]
        assert negative["text"] == f"blurry, {image_service.REGIONAL_NEGATIVE}"
        if number:
            lora = nodes[sampler["model"][0]]["inputs"]
            assert lora["lora_name"] == f"{number}.safetensors"
            assert (lora["strength_model"], lora["strength_clip"]) == (0.8, 0.8)
            assert lora["model"] == ["1", 0]
            assert text["clip"] == negative["clip"] == [sampler["model"][0], 1]
        else:
            assert sampler["model"] == ["1", 0] and text["clip"] == ["1", 1]

        assert composite["destination"] == before
        before = [composite_id, 0]
        back = nodes[composite["source"][0]]["inputs"]
        feather = nodes[composite["mask"][0]]["inputs"]
        width, height = back["width"], back["height"]
        assert composite["x"] + width <= size[0] and composite["y"] + height <= size[1]
        # Feathered only where there is something to blend with.
        assert feather["left"] == (64 if composite["x"] else 0)
        assert feather["right"] == (64 if composite["x"] + width < size[0] else 0)
        assert feather["top"] == (64 if composite["y"] else 0)
        assert feather["bottom"] == (64 if composite["y"] + height < size[1] else 0)
    assert nodes["7"]["inputs"]["images"] == before

    for _, crop in of_class(nodes, "ImageCrop"):
        larger = next(
            inputs
            for _, inputs in of_class(nodes, "ImageScale")
            if nodes[inputs["image"][0]]["inputs"] == crop
        )
        width, height = larger["width"], larger["height"]
        assert width % 8 == 0 and height % 8 == 0
        assert width * height == pytest.approx(768**2, rel=0.05)
        assert width / height == pytest.approx(crop["width"] / crop["height"], rel=0.05)


def test_nodes_between_the_checkpoint_and_the_sampler_get_the_lora_too():
    workflow = options().workflow
    workflow["8"] = {"class_type": "CLIPSetLastLayer", "inputs": {"clip": ["1", 1]}}
    workflow["2"]["inputs"]["clip"] = workflow["3"]["inputs"]["clip"] = ["8", 0]
    workflow["9"] = {"class_type": "FreeU", "inputs": {"model": ["1", 0]}}
    workflow["5"]["inputs"]["model"] = ["9", 0]
    workflow["1"]["inputs"] = {"ckpt_name": "m"}
    text = json.dumps(workflow).replace('"%steps%"', "20")
    workflow = json.loads(text)
    zones = crowd(4).zones[1:2]
    nodes = comfyui_workflow.add_inpainting(workflow, ("2", "5", "6"), zones, 1344, 1024)
    ((lora_id, _),) = of_class(nodes, "LoraLoader")
    sampler = of_class(nodes, "KSampler")[-1][1]
    free_u = nodes[sampler["model"][0]]
    assert free_u == {"class_type": "FreeU", "inputs": {"model": [lora_id, 0]}}
    for name in ("positive", "negative"):
        clip = nodes[sampler[name][0]]["inputs"]["clip"]
        assert nodes[clip[0]]["inputs"] == {"clip": [lora_id, 1]}
    assert workflow == json.loads(text)


@pytest.mark.parametrize("change", ["second pass", "other decoder", "no preview of a decoder"])
def test_many_keep_the_single_prompt_in_an_unclear_workflow(image_server, change):
    workflow = options().workflow
    if change == "second pass":
        workflow["8"] = {"class_type": "KSamplerAdvanced", "inputs": {}}
    elif change == "other decoder":
        workflow["6"]["class_type"] = "VAEDecodeTiled"
    else:
        workflow["6"]["inputs"]["samples"] = ["4", 0]
    loras = [Lora("1.safetensors", None, 0.8)]
    nodes = sent_nodes(image_server, crowd(4), loras, workflow=workflow)
    assert nodes["2"]["inputs"]["text"] == "flat"
    assert nodes["4"]["inputs"]["width"] == 1216
    assert not of_class(nodes, "ImageCrop") and len(of_class(nodes, "LoraLoader")) == 1


def test_painting_in_two_steps_may_take_longer(image_server):
    def handle(request):
        image_server.requests.append(request)
        if request.url.path == "/queue":
            return httpx.Response(200)
        return queued() if request.url.path == "/prompt" else waiting()

    image_server.handle = handle
    with pytest.raises(ImageError):
        image_service.generate_image(COMFYUI, options(), "flat", (), crowd(4))
    assert len(image_server.requests) == image_service.TWO_STEP_MAX_WAIT + 2
