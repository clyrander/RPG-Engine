"""ComfyUI workflows in API format, with placeholders for what changes per image."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

from app.config import RESOURCE_ROOT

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
