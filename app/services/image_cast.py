"""Who can be seen in a scene, and what Python adds for each of them to a structured reply of
the prompt translator. No database or network access here.

The translator only knows people by labels such as "woman A", so it never sees or chooses a
LoRA file.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from app.schemas.scene_image import ScenePrompt

# In characters. The translator shortens a long appearance, but here it is added as it is.
MAX_APPEARANCE = 300
# What someone usually has on may not fit the scene, which only the translator can tell.
_usual_clothes = re.compile(r"usually wears:[^.\n]*\.?", re.IGNORECASE)
# The labels of image_terms.label_people(), which the image model does not understand.
_label = re.compile(r"\b(woman|man|girl|boy|female|male|person) [A-Z]\d*\b")


@dataclass(frozen=True)
class Lora:
    name: str
    trigger: str | None
    weight: float


@dataclass(frozen=True)
class CastEntry:
    """Someone the translator was told about."""

    label: str
    # None for someone in the campaign bible without a sheet.
    character_id: int | None
    appearance: str
    lora: Lora | None = None


@dataclass(frozen=True)
class ResolvedCharacter:
    """Someone in the picture. Without a LoRA, the appearance is all there is to go on."""

    character_id: int | None
    action: str
    appearance: str
    lora: Lora | None


def has_lora(cast: Sequence[CastEntry]) -> bool:
    return any(entry.lora for entry in cast)


def _shortened(appearance: str) -> str:
    text = " ".join(_usual_clothes.sub("", appearance).split()).strip(" ,;")
    if len(text) <= MAX_APPEARANCE:
        return text
    # At the end of a tag, or else of a word.
    cut = text[: MAX_APPEARANCE + 1]
    end = cut.rfind(",") if "," in cut else cut.rfind(" ")
    return cut[: end if end > 0 else MAX_APPEARANCE]


def resolve(scene: ScenePrompt, cast: Sequence[CastEntry]) -> list[ResolvedCharacter]:
    """Match the people in a reply to the cast. Others keep only what the reply says."""
    known = {entry.label.casefold(): entry for entry in cast}
    resolved = []
    for item in scene.characters:
        entry = known.get(item.id.strip().casefold())
        resolved.append(
            ResolvedCharacter(
                character_id=entry.character_id if entry else None,
                action=item.action,
                appearance=_shortened(entry.appearance) if entry else "",
                lora=entry.lora if entry else None,
            )
        )
    return resolved


def _rating_tag(wanted: str, campaign_rating: str) -> str:
    """The translator's rating of the picture, within what the campaign allows."""
    wanted = wanted.strip().casefold().removeprefix("rating:")
    if campaign_rating in ("nsfw", "explicit") and wanted in ("questionable", "explicit"):
        return f"rating:{wanted}"
    return "rating:general"


def flatten(
    scene: ScenePrompt, characters: Sequence[ResolvedCharacter], *, rating: str
) -> str:
    """One line of tags, for a workflow with a single prompt.

    Such a workflow loads no LoRAs, so everyone is described and no trigger word is written.
    """
    setting = scene.scene
    parts = [scene.count, _rating_tag(scene.rating, rating)]
    for item in characters:
        parts += [item.action, item.appearance]
    parts += [setting.place, setting.lighting, setting.mood, setting.background]
    text = ", ".join(" ".join(part.split()) for part in parts if part.strip())
    return _label.sub(r"\1", text)
