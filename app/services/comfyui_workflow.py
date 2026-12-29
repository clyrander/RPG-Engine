"""ComfyUI workflows in API format, with placeholders for what changes per image."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

from app.config import RESOURCE_ROOT
from app.services.image_cast import Lora, Zone

DEFAULT_WORKFLOW = (
    (RESOURCE_ROOT / "app" / "data" / "comfyui_sdxl.json")
    .read_text(encoding="utf-8")
    .strip()
)
PLACEHOLDERS = ("prompt", "negative_prompt", "seed", "width", "height", "model", "steps", "cfg")
MAX_DEPTH = 20
# Several character LoRAs at full weight mix their features.
MULTI_LORA_SCALE = 0.75
# How much a person's part of the picture counts, beside the prompt for all of it.
ZONE_STRENGTH = 1.0
# ComfyUI's smallest area, and the steps its sizes and positions go in.
MIN_AREA = 64
AREA_STEP = 8

_placeholder = re.compile(f"%({'|'.join(PLACEHOLDERS)})%")


def _fill(value: Any, values: Mapping[str, str | float], depth: int = 0) -> Any:
    if depth > MAX_DEPTH:
        raise ValueError("is nested too deeply")
    if isinstance(value, dict):
        return {key: _fill(item, values, depth + 1) for key, item in value.items()}
    if isinstance(value, list):
        return [_fill(item, values, depth + 1) for item in value]
    if not isinstance(value, str):
        return value
    # Alone, a placeholder keeps its type, as ComfyUI wants the seed and size as numbers.
    if match := _placeholder.fullmatch(value):
        return values[match[1]]
    # In a single pass, so a placeholder inside the prompt itself is left alone.
    return _placeholder.sub(lambda match: str(values[match[1]]), value)


def fill(workflow: dict[str, Any], values: Mapping[str, str | float]) -> dict[str, Any]:
    """Replace the placeholders in every node's inputs.

    This works on the parsed workflow, so quotes in a prompt cannot change its structure.
    """
    return {
        node_id: {**node, "inputs": _fill(node["inputs"], values)}
        for node_id, node in workflow.items()
    }


def _checkpoint_loaders(workflow: Mapping[str, Any]) -> list[str]:
    return [
        node_id
        for node_id, node in workflow.items()
        if node["class_type"] == "CheckpointLoaderSimple"
    ]


def supports_loras(workflow: Mapping[str, Any]) -> bool:
    """Whether it is clear where LoRAs belong: after the only checkpoint loader, whose model
    and CLIP are both used."""
    loaders = _checkpoint_loaders(workflow)
    if len(loaders) != 1:
        return False
    links = [value for node in workflow.values() for value in node["inputs"].values()]
    return all([loaders[0], output] in links for output in (0, 1))


def _last_id(workflow: Mapping[str, Any]) -> int:
    return max((int(node_id) for node_id in workflow if node_id.isdecimal()), default=0)


def regional_node(workflow: Mapping[str, Any]) -> str | None:
    """The node of the prompt, if it is clear how to give parts of the picture their own.

    It must be the only CLIPTextEncode with %prompt%, and be used once, as a "positive" input.
    So a second pass at another size, where the areas would be wrong, is left alone. The areas
    are in pixels, so the workflow must also take its size from %width% and %height%.
    """
    text = json.dumps(workflow)
    if not (uses(text, "width") and uses(text, "height")):
        return None
    prompts = [
        node_id
        for node_id, node in workflow.items()
        if node["class_type"] == "CLIPTextEncode"
        and uses(str(node["inputs"].get("text", "")), "prompt")
    ]
    if len(prompts) != 1:
        return None
    links = [
        name
        for node in workflow.values()
        for name, value in node["inputs"].items()
        if value == [prompts[0], 0]
    ]
    return prompts[0] if links == ["positive"] else None


def _span(start: float, end: float, size: int) -> tuple[int, int]:
    """Where a part of one side of the picture begins and how long it is, in pixels."""
    limit = size // AREA_STEP * AREA_STEP
    first, last = (round(edge * size / AREA_STEP) * AREA_STEP for edge in (start, end))
    length = max(min(last, limit) - first, MIN_AREA)
    return max(min(first, limit - length), 0), length


def add_regions(
    workflow: dict[str, Any], node_id: str, zones: Sequence[Zone], width: int, height: int
) -> dict[str, Any]:
    """Combine the prompt of regional_node() with one for each zone, within its area.

    For a filled workflow, which is not changed. The new text nodes use the same CLIP as the
    first, so add_loras() afterwards gives them the LoRAs too.
    """
    prompt = workflow[node_id]
    number = _last_id(workflow)
    added: dict[str, Any] = {}

    def add(class_type: str, inputs: dict[str, Any]) -> list[Any]:
        nonlocal number
        number += 1
        added[str(number)] = {"class_type": class_type, "inputs": inputs}
        return [str(number), 0]

    combined: list[Any] = [node_id, 0]
    for zone in zones:
        text = add(prompt["class_type"], {**prompt["inputs"], "text": zone.text})
        x, area_width = _span(zone.left, zone.right, width)
        y, area_height = _span(zone.top, zone.bottom, height)
        area = add(
            "ConditioningSetArea",
            {
                "conditioning": text,
                "width": area_width,
                "height": area_height,
                "x": x,
                "y": y,
                "strength": ZONE_STRENGTH,
            },
        )
        pair = {"conditioning_1": combined, "conditioning_2": area}
        combined = add("ConditioningCombine", pair)

    rewired = {
        key: {
            **node,
            "inputs": {
                name: combined if value == [node_id, 0] else value
                for name, value in node["inputs"].items()
            },
        }
        for key, node in workflow.items()
    }
    return {**rewired, **added}


def add_loras(workflow: dict[str, Any], loras: Sequence[Lora]) -> dict[str, Any]:
    """Chain a LoraLoader for each LoRA after the checkpoint loader.

    For a workflow that supports_loras(). It is not changed, and returned as it is without any.
    With two or more, each weight is scaled by MULTI_LORA_SCALE.
    """
    if not loras:
        return workflow
    (loader,) = _checkpoint_loaders(workflow)
    last = _last_id(workflow)
    model, clip = [loader, 0], [loader, 1]
    added = {}
    scale = MULTI_LORA_SCALE if len(loras) > 1 else 1
    for number, lora in enumerate(loras, start=last + 1):
        node_id = str(number)
        weight = round(lora.weight * scale, 3)
        added[node_id] = {
            "class_type": "LoraLoader",
            "inputs": {
                "model": model,
                "clip": clip,
                "lora_name": lora.name,
                "strength_model": weight,
                "strength_clip": weight,
            },
        }
        model, clip = [node_id, 0], [node_id, 1]

    # What used the checkpoint's model or CLIP now uses those of the last LoRA. Not its VAE.
    def moved(value: Any) -> Any:
        if value == [loader, 0]:
            return model
        return clip if value == [loader, 1] else value

    rewired = {
        node_id: {**node, "inputs": {key: moved(item) for key, item in node["inputs"].items()}}
        for node_id, node in workflow.items()
    }
    return {**rewired, **added}


def uses(text: str, placeholder: str) -> bool:
    return f"%{placeholder}%" in text


def parse(text: str) -> dict[str, Any]:
    """Read a workflow, or raise ValueError saying what is wrong with it."""
    try:
        workflow = json.loads(text)
        # Values such as NaN can be read but not sent.
        json.dumps(workflow, ensure_ascii=False, allow_nan=False).encode()
    except (ValueError, RecursionError):
        raise ValueError("is not valid JSON") from None
    if not isinstance(workflow, dict) or not all(
        isinstance(node, dict)
        and isinstance(node.get("class_type"), str)
        and isinstance(node.get("inputs"), dict)
        for node in workflow.values()
    ):
        raise ValueError("is not in API format. Export it from ComfyUI with Export (API)")
    filled = fill(workflow, dict.fromkeys(PLACEHOLDERS, ""))
    if filled == fill(workflow, {**dict.fromkeys(PLACEHOLDERS, ""), "prompt": "x"}):
        raise ValueError("needs %prompt% as the text of a node")
    return workflow
