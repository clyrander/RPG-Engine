"""ComfyUI workflows in API format, with placeholders for what changes per image."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

from app.config import RESOURCE_ROOT
from app.services.image_cast import Lora

DEFAULT_WORKFLOW = (
    (RESOURCE_ROOT / "app" / "data" / "comfyui_sdxl.json")
    .read_text(encoding="utf-8")
    .strip()
)
PLACEHOLDERS = ("prompt", "negative_prompt", "seed", "width", "height", "model", "steps", "cfg")
MAX_DEPTH = 20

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


def add_lora(workflow: dict[str, Any], lora: Lora | None) -> dict[str, Any]:
    """Add a LoraLoader after the checkpoint loader.

    For a workflow that supports_loras(). It is not changed, and returned as it is without
    a LoRA.
    """
    if lora is None:
        return workflow
    (loader,) = _checkpoint_loaders(workflow)
    node_id = str(_last_id(workflow) + 1)
    added = {
        "class_type": "LoraLoader",
        "inputs": {
            "model": [loader, 0],
            "clip": [loader, 1],
            "lora_name": lora.name,
            "strength_model": lora.weight,
            "strength_clip": lora.weight,
        },
    }
    # What used the checkpoint's model or CLIP now uses those of the LoRA. Not its VAE.
    moved = ([loader, 0], [loader, 1])
    rewired = {
        key: {
            **node,
            "inputs": {
                name: [node_id, value[1]] if value in moved else value
                for name, value in node["inputs"].items()
            },
        }
        for key, node in workflow.items()
    }
    return {**rewired, node_id: added}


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
