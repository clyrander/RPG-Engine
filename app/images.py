"""Async image generation client (Together AI, Fal.ai or a ComfyUI server) with local storage.

Images are written to DATA_DIR/images/<entry_id>/<uuid>.<png|webp> and served under
/static/images/. Set IMAGE_MOCK_TRANSPORT=1 (or assign `transport_override`) to use an
offline mock transport for tests and smoke runs.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import os
import random
import re
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import httpx
from PIL import Image, UnidentifiedImageError

from . import models
from .database import IMAGES_DIR

logger = logging.getLogger("clyrander.images")

PROVIDERS = ("together", "fal", "comfyui", "disabled")
DEFAULT_MODEL = "black-forest-labs/FLUX.1-schnell"
TOGETHER_URL = "https://api.together.xyz/v1/images/generations"
FAL_BASE_URL = "https://fal.run"
# Fal uses its own model IDs; map the Black Forest Labs names so one setting works for both.
FAL_MODEL_ALIASES = {
    "black-forest-labs/flux.1-schnell": "fal-ai/flux/schnell",
    "black-forest-labs/flux.1-dev": "fal-ai/flux/dev",
}
REQUEST_TIMEOUT = httpx.Timeout(180.0, connect=10.0)
# ComfyUI queues jobs, so the result is polled (seconds). Local models can be slow to load.
COMFYUI_POLL_INTERVAL = 1.0
COMFYUI_POLL_TIMEOUT = 300.0
COMFYUI_MAX_SEED = 2**32 - 1
MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_PROMPT_LENGTH = 2000
WIDTH, HEIGHT = 1024, 768
# Codex images: <entry_id>/<uuid>.ext; scene illustrations: scenes/<thread_id>/<uuid>.ext;
# character portraits: party/<member_id>/<uuid>.ext; world maps: maps/<thread_id>/<uuid>.ext
SAFE_REL_PATH = re.compile(r"^((scenes|party|maps)/)?\d+/[0-9a-f]{32}\.(png|webp)$")
SCENE_PREFIX = "scenes"
PARTY_PREFIX = "party"
MAP_PREFIX = "maps"

transport_override: Optional[httpx.AsyncBaseTransport] = None


class ImageError(Exception):
    """A user-presentable error from the image layer."""


@dataclass
class ImageConfig:
    provider: str
    api_key: str
    model: str
    comfyui_base_url: str = ""
    comfyui_workflow_path: str = ""

    @property
    def enabled(self) -> bool:
        return self.provider in ("together", "fal", "comfyui")


async def load_config() -> ImageConfig:
    s = await models.get_all_settings()
    provider = (s.get("image_provider") or "disabled").strip().lower()
    if s.get("image_generation_enabled") != "true":  # master feature toggle wins
        provider = "disabled"
    return ImageConfig(
        provider=provider if provider in PROVIDERS else "disabled",
        api_key=(s.get("image_api_key") or "").strip(),
        model=(s.get("image_model") or DEFAULT_MODEL).strip(),
        comfyui_base_url=(s.get("comfyui_base_url") or "").strip().rstrip("/"),
        comfyui_workflow_path=(s.get("comfyui_workflow_path") or "").strip(),
    )


def build_prompt(base: Optional[str], context: Optional[str]) -> str:
    """Combine the situational context with the entry's physical anchor prompt."""
    parts = [p.strip().strip(",").strip() for p in (context, base) if p and p.strip()]
    return ", ".join(parts)[:MAX_PROMPT_LENGTH]


def fal_model_id(model: str) -> str:
    return FAL_MODEL_ALIASES.get(model.lower(), model)


# --- Mock transport ----------------------------------------------------------

def _placeholder_png(text: str = "") -> bytes:
    """A small deterministic gradient PNG so mock images are real, viewable files."""
    seed = sum(text.encode()) % 255
    img = Image.new("RGB", (256, 192))
    img.putdata([((x + seed) % 256, (y * 2) % 256, 120) for y in range(192) for x in range(256)])
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _mock_handler(request: httpx.Request) -> httpx.Response:
    if request.method == "GET" and "/history/" in request.url.path:  # ComfyUI job status
        image = {"filename": "mock.png", "subfolder": "", "type": "output"}
        return httpx.Response(200, json={request.url.path.rsplit("/", 1)[1]: {"outputs": {"1": {"images": [image]}}}})
    if request.method == "GET":  # image download (Fal returns URLs, ComfyUI uses /view)
        return httpx.Response(200, content=_placeholder_png(str(request.url)),
                              headers={"Content-Type": "image/png"})
    if request.url.path.endswith("/prompt"):  # ComfyUI job submission
        return httpx.Response(200, json={"prompt_id": uuid.uuid4().hex})
    body = json.loads(request.content or b"{}")
    png = _placeholder_png(body.get("prompt", ""))
    if request.url.host == "api.together.xyz":
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(png).decode()}]})
    return httpx.Response(200, json={"images": [{"url": "https://mock.fal.media/image.png"}]})


def mock_transport() -> httpx.MockTransport:
    return httpx.MockTransport(_mock_handler)


def _transport() -> Optional[httpx.AsyncBaseTransport]:
    if transport_override is not None:
        return transport_override
    if os.getenv("IMAGE_MOCK_TRANSPORT", "").lower() in ("1", "true", "yes"):
        return mock_transport()
    return None


# --- Provider calls ----------------------------------------------------------

def _raise_for_status(resp: httpx.Response, provider: str) -> None:
    if resp.status_code == 200:
        return
    detail = ""
    try:
        data = resp.json()
        err = data.get("error") if isinstance(data, dict) else None
        detail = err.get("message", "") if isinstance(err, dict) else str(err or data.get("detail") or "")
    except (ValueError, AttributeError):
        detail = resp.text[:200]
    logger.error("%s image API returned %s: %s", provider, resp.status_code, detail)
    hints = {401: "The image API key was rejected.", 402: "Insufficient credits on the image API account.",
             403: "The image API key is not allowed to use this model.",
             404: "Image model not found. Check the model ID.",
             422: "The image API rejected the request parameters.",
             429: "Rate limited by the image provider. Wait a moment and try again."}
    raise ImageError(hints.get(resp.status_code, f"Image API error ({resp.status_code}).")
                     + (f" Details: {detail[:200]}" if detail else ""))


async def _download(client: httpx.AsyncClient, url: str) -> bytes:
    resp = await client.get(url)
    if resp.status_code != 200:
        raise ImageError(f"Could not download the generated image ({resp.status_code}).")
    return resp.content


async def _together(client: httpx.AsyncClient, prompt: str, config: ImageConfig) -> bytes:
    steps = 4 if "schnell" in config.model.lower() else 28
    payload = {"model": config.model, "prompt": prompt, "width": WIDTH, "height": HEIGHT,
               "steps": steps, "n": 1, "response_format": "b64_json"}
    resp = await client.post(TOGETHER_URL, json=payload,
                             headers={"Authorization": f"Bearer {config.api_key}"})
    _raise_for_status(resp, "Together")
    try:
        item = resp.json()["data"][0]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise ImageError("The image API returned an unexpected response format.") from exc
    if item.get("b64_json"):
        return base64.b64decode(item["b64_json"])
    if item.get("url"):
        return await _download(client, item["url"])
    raise ImageError("The image API returned no image.")


async def _fal(client: httpx.AsyncClient, prompt: str, config: ImageConfig) -> bytes:
    payload = {"prompt": prompt, "image_size": {"width": WIDTH, "height": HEIGHT},
               "num_images": 1, "enable_safety_checker": True}
    resp = await client.post(f"{FAL_BASE_URL}/{fal_model_id(config.model)}", json=payload,
                             headers={"Authorization": f"Key {config.api_key}"})
    _raise_for_status(resp, "Fal")
    try:
        url = resp.json()["images"][0]["url"]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise ImageError("The image API returned an unexpected response format.") from exc
    if url.startswith("data:"):
        return base64.b64decode(url.split(",", 1)[1])
    return await _download(client, url)


def _load_comfyui_workflow(path: str, prompt: str) -> dict:
    """Read an API-format workflow file and fill in its {{PROMPT}} and {{SEED}} placeholders."""
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except (OSError, ValueError) as exc:
        logger.error("Could not read ComfyUI workflow %s: %s", path, exc)
        raise ImageError("Could not read the ComfyUI workflow file. Check the path in Settings.") from exc
    if "{{PROMPT}}" not in text:
        logger.warning("ComfyUI workflow %s has no {{PROMPT}} placeholder; the prompt is not used", path)
    seed = str(random.randint(0, COMFYUI_MAX_SEED))
    # A quoted "{{SEED}}" keeps the file valid JSON but must still become a number. The prompt
    # goes last, so placeholder-like text inside it is left alone.
    text = text.replace('"{{SEED}}"', seed).replace("{{SEED}}", seed)
    text = text.replace("{{PROMPT}}", json.dumps(prompt)[1:-1])  # escaped for use inside a JSON string
    try:
        workflow = json.loads(text)
    except ValueError as exc:
        raise ImageError("The ComfyUI workflow file is not valid JSON.") from exc
    if (not isinstance(workflow, dict) or not workflow
            or not all(isinstance(node, dict) and "class_type" in node for node in workflow.values())):
        raise ImageError("The ComfyUI workflow must be exported in API format.")
    return workflow


def _comfyui_image(entry: dict) -> dict:
    """Pick the result image from a finished history entry, preferring saved output over previews."""
    status = entry.get("status") or {}
    if status.get("status_str") == "error":
        detail = next((str(data.get("exception_message") or "") for event, data in status.get("messages") or []
                       if event == "execution_error"), "").strip()
        logger.error("ComfyUI workflow failed: %s", detail)
        raise ImageError("The ComfyUI workflow failed." + (f" Details: {detail[:200]}" if detail else ""))
    found = [image for output in (entry.get("outputs") or {}).values() for image in output.get("images") or []]
    if not found:
        raise ImageError("The ComfyUI workflow finished without producing an image.")
    return next((image for image in found if image.get("type") == "output"), found[0])


async def _comfyui(client: httpx.AsyncClient, prompt: str, config: ImageConfig) -> bytes:
    base_url = config.comfyui_base_url.rstrip("/")
    if not base_url.startswith(("http://", "https://")):
        raise ImageError("The ComfyUI base URL must start with http:// or https://.")
    workflow = _load_comfyui_workflow(config.comfyui_workflow_path, prompt)
    resp = await client.post(f"{base_url}/prompt", json={"prompt": workflow})
    if resp.status_code == 404:
        raise ImageError("ComfyUI was not found at the configured base URL.")
    _raise_for_status(resp, "ComfyUI")
    try:
        prompt_id = resp.json()["prompt_id"]
        deadline = time.monotonic() + COMFYUI_POLL_TIMEOUT
        while True:
            resp = await client.get(f"{base_url}/history/{prompt_id}")
            _raise_for_status(resp, "ComfyUI")
            entry = resp.json().get(prompt_id)  # absent until the job has finished
            if entry:
                break
            if time.monotonic() >= deadline:
                raise ImageError("ComfyUI took too long to generate the image. Please try again.")
            await asyncio.sleep(COMFYUI_POLL_INTERVAL)
        image = _comfyui_image(entry)
        params = {"filename": image["filename"], "subfolder": image.get("subfolder") or "",
                  "type": image.get("type") or "output"}
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ImageError("ComfyUI returned an unexpected response format.") from exc
    return await _download(client, str(httpx.URL(f"{base_url}/view", params=params)))


# --- Storage -----------------------------------------------------------------

def save_image(data: bytes, entry_id: int, prefix: str = "") -> str:
    """Validate bytes as an image and store them; return the path relative to IMAGES_DIR.

    PNG stays lossless; every other format is re-encoded to WebP. Re-encoding through
    Pillow also guarantees that no non-image payload ever lands in the served directory.
    """
    if not data or len(data) > MAX_IMAGE_BYTES:
        raise ImageError("The generated image was empty or too large.")
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except (UnidentifiedImageError, OSError) as exc:
        raise ImageError("The image API returned data that is not a valid image.") from exc
    is_png = img.format == "PNG"
    if img.mode not in ("RGB", "RGBA"):
        img = img.convert("RGBA" if "A" in img.getbands() else "RGB")

    if prefix not in ("", SCENE_PREFIX, PARTY_PREFIX, MAP_PREFIX):
        raise ValueError(f"Unsupported image folder prefix: {prefix!r}")
    rel_dir = f"{prefix}/{int(entry_id)}" if prefix else str(int(entry_id))
    folder = IMAGES_DIR / rel_dir
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o755)
    if prefix:
        os.chmod(folder.parent, 0o755)
    filename = f"{uuid.uuid4().hex}.{'png' if is_png else 'webp'}"
    target = folder / filename
    tmp = folder / f".{filename}.tmp"
    img.save(tmp, format="PNG" if is_png else "WEBP", **({"optimize": True} if is_png else {"quality": 90}))
    os.chmod(tmp, 0o644)
    tmp.replace(target)  # atomic: never serve a half-written file
    return f"{rel_dir}/{filename}"


def delete_image_files(rel_paths: list[str]) -> None:
    for rel in rel_paths:
        if not SAFE_REL_PATH.match(rel or ""):
            continue
        path: Path = IMAGES_DIR / rel
        try:
            path.unlink(missing_ok=True)
            if not any(path.parent.iterdir()):
                path.parent.rmdir()
        except OSError as exc:
            logger.warning("Could not delete image %s: %s", rel, exc)


# --- Public API ----------------------------------------------------------------

async def generate_image(prompt: str, entry_id: int, config: Optional[ImageConfig] = None,
                         transport: Optional[httpx.AsyncBaseTransport] = None, prefix: str = "") -> str:
    """Generate an image for `prompt`, save it for `entry_id`, and return its relative path.

    With prefix="scenes", `entry_id` is a thread id and the file goes to scenes/<thread_id>/.
    With prefix="party", it is a party member id and the file goes to party/<member_id>/.
    With prefix="maps", it is a thread id and the file goes to maps/<thread_id>/.
    """
    config = config or await load_config()
    if not config.enabled:
        raise ImageError("Image generation is disabled. Choose a provider in Settings.")
    if config.provider == "comfyui":
        if not config.comfyui_base_url or not config.comfyui_workflow_path:
            raise ImageError("ComfyUI needs both a base URL and a workflow path. Add them in Settings.")
    elif not config.api_key:
        raise ImageError("No image API key configured. Add one in Settings.")
    if not prompt.strip():
        raise ImageError("The image prompt is empty.")
    call = {"together": _together, "fal": _fal, "comfyui": _comfyui}[config.provider]
    try:
        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT, follow_redirects=True,
                                     transport=transport or _transport()) as client:
            data = await call(client, prompt, config)
    except httpx.TimeoutException as exc:
        raise ImageError("The image provider took too long to respond. Please try again.") from exc
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        logger.error("Image API connection error: %s", exc)
        raise ImageError("Could not reach the image API. Check your network.") from exc
    except (ValueError, TypeError) as exc:  # e.g. malformed base64
        raise ImageError("The image API returned an unreadable image.") from exc
    rel = save_image(data, entry_id, prefix)
    source = Path(config.comfyui_workflow_path).name if config.provider == "comfyui" else config.model
    logger.info("Generated image %s via %s (%s)", rel, config.provider, source)
    return rel

