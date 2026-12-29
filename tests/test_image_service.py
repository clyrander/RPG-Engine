from __future__ import annotations

import base64
import json

import httpx
import pytest

from app.errors import ImageError
from app.services import comfyui_workflow, image_service
from app.services.image_cast import Lora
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


def test_the_lora_comes_after_the_checkpoint():
    workflow = options().workflow
    nodes = comfyui_workflow.add_lora(workflow, Lora("%seed%.safetensors", None, 0.5))
    # The stored workflow is left as it was.
    assert workflow == options().workflow
    assert list(nodes) == [*workflow, "8"]
    assert nodes["8"]["inputs"] == {
        "model": ["1", 0],
        "clip": ["1", 1],
        "lora_name": "%seed%.safetensors",
        "strength_model": 0.5,
        "strength_clip": 0.5,
    }
    assert nodes["5"]["inputs"]["model"] == ["8", 0]
    assert nodes["2"]["inputs"]["clip"] == nodes["3"]["inputs"]["clip"] == ["8", 1]
    assert nodes["6"] == workflow["6"]
    assert comfyui_workflow.add_lora(workflow, None) is workflow


def test_loras_need_one_checkpoint_loader_whose_model_and_clip_are_used():
    workflow = options().workflow
    assert comfyui_workflow.supports_loras(workflow)
    assert not comfyui_workflow.supports_loras({**workflow, "8": workflow["1"]})
    others = {key: node for key, node in workflow.items() if key != "1"}
    assert not comfyui_workflow.supports_loras(others)
    assert not comfyui_workflow.supports_loras({"1": workflow["1"], "5": workflow["5"]})


def test_loras_are_sent_with_the_workflow(image_server):
    image_server.replies = [queued(), finished({"7": {"images": [PREVIEW]}}), image()]
    lora = Lora("%seed%.safetensors", "elara_char", 0.7)
    image_service.generate_image(COMFYUI, options(), "a harbour", lora)
    nodes = json.loads(image_server.requests[0].content)["prompt"]
    # Not taken for a placeholder.
    assert nodes["8"]["inputs"]["lora_name"] == "%seed%.safetensors"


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
