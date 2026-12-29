"""Clients for image servers: OpenAI-compatible APIs, including OpenRouter, and ComfyUI.

Nothing is retried, as an image may have been made and billed already. As in
llm_service, error messages never include the server's reply.
"""

from __future__ import annotations

import base64
import json
import logging
import re
import secrets
import time
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

import httpx

from app.config import MIB
from app.errors import ImageError
from app.services import comfyui_workflow
from app.services.image_cast import Lora, RegionalPrompt
from app.services.image_files import image_extension
from app.services.settings_service import ImageConnection, ImageOptions

logger = logging.getLogger(__name__)

SHORT_TIMEOUT = httpx.Timeout(30, connect=5)
# These APIs answer only once the image is finished.
IMAGE_TIMEOUT = httpx.Timeout(300, connect=5)
# For ComfyUI, including its queue and loading the model.
COMFYUI_MAX_WAIT = 300
# With four or more people, each is painted again after the whole picture.
TWO_STEP_MAX_WAIT = 600
COMFYUI_POLL_DELAY = 1

MAX_IMAGE_BYTES = 32 * MIB
# Base64 needs four bytes for every three, and there is some JSON around it.
MAX_JSON_BYTES = MAX_IMAGE_BYTES * 4 // 3 + MIB
# A landscape size that SDXL models are trained on.
DEFAULT_COMFYUI_SIZE = "1216x832"
# Added where people have parts of their own, which invites pictures made of pieces.
REGIONAL_NEGATIVE = (
    "collage, split screen, multiple views, grid, montage, poster, duplicate character, "
    "cloned face"
)

_prompt_id = re.compile(r"[A-Za-z0-9-]{1,64}")


def _client(timeout: httpx.Timeout) -> httpx.Client:
    # Redirects stay off, so prompts and keys only go to the configured server.
    return httpx.Client(timeout=timeout, follow_redirects=False)


def _check_status(status: int) -> None:
    if 200 <= status < 300:
        return
    messages = {
        400: "The image server did not accept the request. Check the image settings",
        401: "The image server rejected the API key",
        402: "The image provider account is out of credit",
        403: "The image server refused the request. Check the API key and content rules",
        404: "The image server did not find the model or address. Check Settings",
        429: "The image server is receiving too many requests. Try again shortly",
    }
    raise ImageError(messages.get(status, f"The image server answered with status {status}"))


def _request(
    connection: ImageConnection,
    method: str,
    url: str | httpx.URL,
    *,
    timeout: httpx.Timeout = SHORT_TIMEOUT,
    limit: int = MAX_JSON_BYTES,
    body: dict[str, Any] | None = None,
    params: dict[str, str] | None = None,
) -> bytes:
    """Send one request and return the reply, giving up if it is too large."""
    headers = {"Authorization": f"Bearer {connection.api_key}"} if connection.api_key else {}
    content = bytearray()
    try:
        with (
            _client(timeout) as client,
            client.stream(method, url, headers=headers, json=body, params=params) as response,
        ):
            _check_status(response.status_code)
            for chunk in response.iter_bytes():
                content += chunk
                if len(content) > limit:
                    raise ImageError("The image server sent too much data")
    except (httpx.ReadTimeout, httpx.WriteTimeout) as exc:
        raise ImageError("The image server took too long to answer") from exc
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        raise ImageError("The image server could not be reached. Is it running?") from exc
    return bytes(content)


def _request_json(connection: ImageConnection, method: str, path: str, **options: Any) -> Any:
    content = _request(connection, method, f"{connection.base_url}{path}", **options)
    try:
        return json.loads(content)
    except (ValueError, RecursionError) as exc:
        raise ImageError("The image server sent an unexpected reply") from exc


# --- OpenAI-compatible APIs --------------------------------------------------


def _download(connection: ImageConnection, address: str) -> bytes:
    """Fetch an image from the configured server only.

    Otherwise a reply could make the app send requests to any address it can reach.
    """
    try:
        base = httpx.URL(connection.base_url)
        url = base.join(address)
    except httpx.InvalidURL as exc:
        raise ImageError("The image server sent an unexpected reply") from exc
    if (url.scheme, url.host, url.port) != (base.scheme, base.host, base.port):
        raise ImageError("The image is on another server than the one in Settings")
    return _request(connection, "GET", url, limit=MAX_IMAGE_BYTES)


def _generate_openai(connection: ImageConnection, options: ImageOptions, prompt: str) -> bytes:
    body = {"model": options.model, "prompt": prompt, "n": 1}
    if options.size:
        body["size"] = options.size
    reply = _request_json(
        connection, "POST", "/images/generations", timeout=IMAGE_TIMEOUT, body=body
    )
    try:
        image = reply["data"][0]
        encoded, address = image.get("b64_json"), image.get("url")
        if isinstance(encoded, str) and encoded:
            return base64.b64decode(encoded, validate=True)
    except (ValueError, LookupError, TypeError, AttributeError) as exc:
        raise ImageError("The image server sent an unexpected reply") from exc
    if not isinstance(address, str) or not address:
        raise ImageError("The image server sent no image")
    return _download(connection, address)


# --- ComfyUI -----------------------------------------------------------------


def _wait_for_comfyui(
    connection: ImageConnection, prompt_id: str, max_wait: int
) -> dict[str, Any]:
    """Wait for a workflow to finish and return its entry in the history."""
    deadline = time.monotonic() + max_wait
    while time.monotonic() < deadline:
        history = _request_json(connection, "GET", f"/history/{prompt_id}")
        # Empty while the workflow is waiting or running.
        entry = history.get(prompt_id) if isinstance(history, dict) else None
        if isinstance(entry, dict):
            return entry
        time.sleep(COMFYUI_POLL_DELAY)
    try:
        # Only removes it if it has not started. Stopping it could hit someone else's.
        _request(
            connection, "POST", f"{connection.base_url}/queue", body={"delete": [prompt_id]}
        )
    except ImageError as exc:
        logger.warning("Could not remove a workflow from ComfyUI's queue: %s", exc)
    raise ImageError("ComfyUI took too long to make the image")


def _find_output(entry: dict[str, Any]) -> dict[str, str]:
    """The parameters for /view of the first saved image, or else the first preview."""
    status, outputs = entry.get("status"), entry.get("outputs")
    if isinstance(status, dict) and status.get("status_str") == "error":
        raise ImageError("ComfyUI could not finish the workflow. See its console")
    keys = ("filename", "subfolder", "type")
    images = [
        {key: image[key] for key in keys}
        for output in (outputs.values() if isinstance(outputs, dict) else ())
        if isinstance(output, dict) and isinstance(output.get("images"), list)
        for image in output["images"]
        if isinstance(image, dict) and all(isinstance(image.get(key), str) for key in keys)
    ]
    if not images:
        raise ImageError("The workflow made no image. It needs a Save or Preview Image node")
    return next((image for image in images if image["type"] == "output"), images[0])


def _generate_comfyui(
    connection: ImageConnection,
    options: ImageOptions,
    prompt: str,
    loras: Sequence[Lora],
    regional: RegionalPrompt | None,
) -> bytes:
    width, height = map(int, (options.size or DEFAULT_COMFYUI_SIZE).split("x"))
    # Without a place for the zones, everyone stays in the one prompt.
    node, two_step = None, None
    if regional and regional.two_step:
        if two_step := comfyui_workflow.two_step_nodes(options.workflow):
            node = two_step[0]
            row = len(regional.zones) < 6
            width, height = comfyui_workflow.ROW_SIZE if row else comfyui_workflow.GRID_SIZE
    elif regional:
        node = comfyui_workflow.regional_node(options.workflow)
        # Three columns are too narrow in a picture that is not wide.
        if node and len(regional.zones) == 3 and width <= height:
            if width == height:
                width, height = map(int, DEFAULT_COMFYUI_SIZE.split("x"))
            else:
                width, height = height, width
    zones = regional.zones if regional and node else ()
    negative = options.negative_prompt
    if regional and node:
        prompt = regional.base
        negative = ", ".join(filter(None, (negative, REGIONAL_NEGATIVE)))
    seed = secrets.randbelow(2**32)
    workflow = comfyui_workflow.fill(
        options.workflow,
        {
            "prompt": prompt,
            "negative_prompt": negative,
            "seed": seed,
            "width": width,
            "height": height,
            "model": options.model,
            "steps": options.steps,
            "cfg": options.cfg,
        },
    )
    # After filling in, so a tag or a file name is never taken for a placeholder. The LoRAs
    # come last, to reach the text nodes of the zones.
    if two_step:
        # The LoRAs are only loaded where their person is painted again.
        inpainted = comfyui_workflow.add_inpainting(workflow, two_step, zones, width, height)
        workflow = comfyui_workflow.add_regions(inpainted, node, zones, width, height)
    else:
        if node:
            workflow = comfyui_workflow.add_regions(workflow, node, zones, width, height)
        workflow = comfyui_workflow.add_loras(workflow, loras)
    # Only shown with RPG_LOG_LEVEL=DEBUG, as they tell what happens in the story.
    logger.debug("ComfyUI final_prompt=%r negative_prompt=%r", prompt, negative)
    logger.debug("ComfyUI seed=%d size=%dx%d", seed, width, height)
    for zone in zones:
        logger.debug("ComfyUI zone_prompt=%r", zone.text)
        box = (zone.left, zone.top, zone.right, zone.bottom)
        logger.debug("ComfyUI zone_box=%s", box)
        if two_step:
            logger.debug("ComfyUI inpaint_prompt=%r", zone.detail)
    reply = _request_json(connection, "POST", "/prompt", body={"prompt": workflow})
    prompt_id = reply.get("prompt_id") if isinstance(reply, dict) else None
    # It becomes part of an address.
    if not isinstance(prompt_id, str) or not _prompt_id.fullmatch(prompt_id):
        raise ImageError("ComfyUI sent an unexpected reply")
    max_wait = TWO_STEP_MAX_WAIT if two_step else COMFYUI_MAX_WAIT
    output = _find_output(_wait_for_comfyui(connection, prompt_id, max_wait))
    return _request(
        connection, "GET", f"{connection.base_url}/view", limit=MAX_IMAGE_BYTES, params=output
    )


# --- Shared ------------------------------------------------------------------


def with_prefix(prefix: str, prompt: str) -> str:
    if not prefix:
        return prompt
    return f"{prefix}{' ' if prefix[-1] in '.,:;!' else ', '}{prompt}"


def generate_image(
    connection: ImageConnection,
    options: ImageOptions,
    prompt: str,
    loras: Sequence[Lora] = (),
    regional: RegionalPrompt | None = None,
) -> bytes:
    """Make one image and return it as PNG, JPEG or WebP. This can take minutes.

    Only ComfyUI loads LoRAs and uses the regional prompt, which then replaces the prompt.
    """
    prompt = with_prefix(options.prompt_prefix, prompt)
    if regional:
        zones = tuple(
            replace(zone, detail=with_prefix(options.prompt_prefix, zone.detail))
            if zone.detail
            else zone
            for zone in regional.zones
        )
        base = with_prefix(options.prompt_prefix, regional.base)
        regional = replace(regional, base=base, zones=zones)
    if connection.provider == "comfyui":
        data = _generate_comfyui(connection, options, prompt, loras, regional)
    else:
        data = _generate_openai(connection, options, prompt)
    if len(data) > MAX_IMAGE_BYTES or image_extension(data) is None:
        raise ImageError("The image server did not send a usable PNG, JPEG or WebP image")
    return data


def list_models(connection: ImageConnection) -> list[str]:
    paths = {"openrouter": "/images/models", "comfyui": "/models/checkpoints"}
    reply = _request_json(connection, "GET", paths.get(connection.provider, "/models"))
    try:
        if connection.provider == "comfyui":
            return sorted({str(name) for name in reply})
        return sorted({str(model["id"]) for model in reply["data"]})
    except (LookupError, TypeError) as exc:
        raise ImageError("The image server sent an unexpected model list") from exc


def list_loras(connection: ImageConnection) -> list[str]:
    """The LoRA files that ComfyUI can load."""
    reply = _request_json(connection, "GET", "/models/loras")
    if not isinstance(reply, list):
        raise ImageError("The image server sent an unexpected LoRA list")
    return [str(name) for name in reply]
