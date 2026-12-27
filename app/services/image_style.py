"""How a campaign's own style changes its pictures. No database or network access here.

The player's settings come first, and the style adds to them or replaces single values. It is
from a file that can come from anyone, so it never chooses a server or a model that costs money.
"""

from __future__ import annotations

import json
from dataclasses import replace

from app.schemas.blueprint import Blueprint, StyleProfile
from app.schemas.common import MATURE_RATINGS
from app.services import comfyui_workflow
from app.services.image_service import with_prefix
from app.services.prompt_service import UNWANTED_IMAGE_TERMS
from app.services.settings_service import ImageOptions

PORTRAIT_SIZE = "1024x1024"
# Tags that some models know. The ratings for adults have none, as such a tag would sexualize
# every picture, whatever the scene is about.
RATING_TAGS: dict[str, str] = {
    "general": "rating_safe",
    "sensitive": "rating_safe",
    "nsfw": "",
    "explicit": "",
}


def _flat(text: str) -> str:
    return " ".join(text.split())


def profile(bible: Blueprint | None, rating: str) -> StyleProfile:
    """The style to use with the rating that the campaign has now.

    The tags go straight to the image server, past the rules for the prompt translator. So
    those written for adults are left out if the campaign is no longer rated for them.
    """
    if bible is None:
        return StyleProfile()
    style = bible.style_profile
    if bible.content_rating in MATURE_RATINGS and rating not in MATURE_RATINGS:
        return style.model_copy(update={"positive": "", "checkpoint": None})
    return style


def mood(bible: Blueprint | None, style: StyleProfile) -> str:
    """What the light and the surroundings of a portrait should fit. Can be empty."""
    parts = {
        "Tone": bible.tone.description if bible is not None else "",
        "Style, which is added to the prompt by itself": style.positive,
    }
    return "\n".join(f"{name}: {_flat(text)}" for name, text in parts.items() if text)


def _prefix(*parts: str) -> str:
    joined = ""
    for part in filter(None, parts):
        joined = with_prefix(joined, part)
    return joined


def apply(
    options: ImageOptions, style: StyleProfile, rating: str, *, provider: str, portrait: bool
) -> ImageOptions:
    """The player's settings together with the style."""
    is_comfyui = provider == "comfyui"
    size = options.size
    # Without a size in Settings, other servers choose, as some models accept none.
    if size or is_comfyui:
        own = style.portrait_size or PORTRAIT_SIZE if portrait else style.scene_size
        size = own or size
    tag = RATING_TAGS[rating] if style.rating_tags else ""
    negative = [options.negative_prompt, _flat(style.negative), UNWANTED_IMAGE_TERMS[rating]]
    changed = replace(
        options,
        size=size,
        prompt_prefix=_prefix(options.prompt_prefix, tag, _flat(style.positive)),
        negative_prompt=", ".join(filter(None, negative)),
    )
    if not is_comfyui:
        return changed
    return replace(
        changed,
        steps=options.steps if style.steps is None else style.steps,
        cfg=options.cfg if style.cfg is None else style.cfg,
    )


def wanted_model(options: ImageOptions, style: StyleProfile, *, provider: str) -> str | None:
    """The style's own model, if it is another one and could be used. ComfyUI may lack it."""
    if provider != "comfyui" or style.checkpoint in (None, options.model):
        return None
    # A workflow of the player's own may name its model itself.
    has_place = comfyui_workflow.uses(json.dumps(options.workflow), "model")
    return style.checkpoint if has_place else None
