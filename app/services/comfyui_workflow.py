"""ComfyUI workflows in API format, with placeholders for what changes per image."""

from __future__ import annotations

import json
import math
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
# With four or more people, the whole picture is made at one of these sizes, whatever the
# settings say: wide for a row of four or five, and taller for the two rows of six.
ROW_SIZE = (1536, 896)
GRID_SIZE = (1344, 1024)
# Each person is then painted again at about as many pixels as a square with this side.
INPAINT_SIDE = 768
# How much of the first picture that may change, from 0 to 1.
INPAINT_DENOISE = 0.55
# In pixels, on the sides of a part that lie inside the picture.
FEATHER = 64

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


def two_step_nodes(workflow: Mapping[str, Any]) -> tuple[str, str, str] | None:
    """The nodes of the prompt, the sampler and the decoder, if it is clear how to paint parts
    of the picture again.

    It takes a regional_node() and support for LoRAs, one KSampler that uses that prompt, and
    one VAEDecode of what it makes.
    """
    prompt = regional_node(workflow)
    if prompt is None or not supports_loras(workflow):
        return None
    samplers = [key for key, node in workflow.items() if "KSampler" in node["class_type"]]
    if len(samplers) != 1:
        return None
    sampler = workflow[samplers[0]]
    if sampler["class_type"] != "KSampler" or sampler["inputs"].get("positive") != [prompt, 0]:
        return None
    decoders = [
        key
        for key, node in workflow.items()
        if node["class_type"] == "VAEDecode" and node["inputs"].get("samples") == [samplers[0], 0]
    ]
    return (prompt, samplers[0], decoders[0]) if len(decoders) == 1 else None


def _working_size(width: int, height: int) -> tuple[int, int]:
    """The size to paint a part at, with the same shape."""
    scale = INPAINT_SIDE / math.sqrt(width * height)
    return tuple(round(side * scale / AREA_STEP) * AREA_STEP for side in (width, height))


def add_inpainting(
    workflow: dict[str, Any],
    nodes: tuple[str, str, str],
    zones: Sequence[Zone],
    width: int,
    height: int,
) -> dict[str, Any]:
    """Paint each zone again from its detail, one after another, and save the result.

    For a filled workflow, which is not changed, and the nodes of its two_step_nodes(). Use
    add_regions() first or after, but not add_loras(): each zone gets only its own LoRA, at
    full weight, and the first picture none. What used the decoded image uses the last one.
    """
    prompt_id, sampler_id, decoder_id = nodes
    prompt, sampler = workflow[prompt_id], workflow[sampler_id]["inputs"]
    vae = workflow[decoder_id]["inputs"]["vae"]
    (loader,) = _checkpoint_loaders(workflow)
    number = _last_id(workflow)
    added: dict[str, Any] = {}

    def add(class_type: str, inputs: dict[str, Any]) -> list[Any]:
        nonlocal number
        number += 1
        added[str(number)] = {"class_type": class_type, "inputs": inputs}
        return [str(number), 0]

    def with_lora(value: Any, lora: list[Any], copies: dict[str, str], depth: int = 0) -> Any:
        """The same input, but with the LoRA after the checkpoint. What lies between them,
        such as a CLIPSetLastLayer, is copied for it."""
        is_link = isinstance(value, list) and len(value) == 2 and isinstance(value[0], str)
        if not (is_link and value[0] in workflow):
            return value
        source, output = value
        if source == loader:
            return [lora[0], output] if output in (0, 1) else value
        # A loop, which ComfyUI refuses by itself.
        if depth > MAX_DEPTH:
            return value
        if source not in copies:
            node = workflow[source]
            inputs = {
                name: with_lora(item, lora, copies, depth + 1)
                for name, item in node["inputs"].items()
            }
            if inputs == node["inputs"]:
                return value
            copies[source] = add(node["class_type"], inputs)[0]
        return [copies[source], output]

    image: list[Any] = [decoder_id, 0]
    for index, zone in enumerate(zones):
        x, part_width = _span(zone.left, zone.right, width)
        y, part_height = _span(zone.top, zone.bottom, height)
        model, clip, negative = sampler["model"], prompt["inputs"]["clip"], sampler["negative"]
        if lora := zone.lora:
            loaded = add(
                "LoraLoader",
                {
                    "model": [loader, 0],
                    "clip": [loader, 1],
                    "lora_name": lora.name,
                    "strength_model": lora.weight,
                    "strength_clip": lora.weight,
                },
            )
            copies: dict[str, str] = {}
            model, clip, negative = (
                with_lora(value, loaded, copies) for value in (model, clip, negative)
            )
        text = {**prompt["inputs"], "clip": clip, "text": zone.detail}
        positive = add(prompt["class_type"], text)

        def scaled(source: list[Any], size: tuple[int, int]) -> list[Any]:
            inputs = {"image": source, "upscale_method": "lanczos", "crop": "disabled"}
            return add("ImageScale", {**inputs, "width": size[0], "height": size[1]})

        box = {"width": part_width, "height": part_height}
        part = add("ImageCrop", {"image": image, **box, "x": x, "y": y})
        larger = scaled(part, _working_size(part_width, part_height))
        latent = add("VAEEncode", {"pixels": larger, "vae": vae})
        inputs = {**sampler, "model": model, "positive": positive, "negative": negative}
        inputs |= {"latent_image": latent, "denoise": INPAINT_DENOISE}
        # With less than 1 to denoise, KSampler still takes all the steps it is given.
        if isinstance(steps := inputs.get("steps"), int):
            inputs["steps"] = max(1, round(steps * INPAINT_DENOISE))
        if isinstance(seed := inputs.get("seed"), int):
            inputs["seed"] = seed + index + 1
        painted = add("VAEDecode", {"samples": add("KSampler", inputs), "vae": vae})
        smaller = scaled(painted, (part_width, part_height))
        mask = add("SolidMask", {"value": 1.0, **box})
        # The edges of the picture have nothing to blend with.
        inside = {
            "left": x > 0,
            "top": y > 0,
            "right": x + part_width < width // AREA_STEP * AREA_STEP,
            "bottom": y + part_height < height // AREA_STEP * AREA_STEP,
        }
        feather = {side: FEATHER if is_inside else 0 for side, is_inside in inside.items()}
        mask = add("FeatherMask", {"mask": mask, **feather})
        image = add(
            "ImageCompositeMasked",
            {
                "destination": image,
                "source": smaller,
                "x": x,
                "y": y,
                "resize_source": False,
                "mask": mask,
            },
        )

    rewired = {
        key: {
            **node,
            "inputs": {
                name: image if value == [decoder_id, 0] else value
                for name, value in node["inputs"].items()
            },
        }
        for key, node in workflow.items()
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
