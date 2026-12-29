"""Who can be seen in a scene, and what Python adds for each of them to a structured reply of
the prompt translator. No database or network access here.

The translator only knows people by labels such as "woman A", so it never sees or chooses a
LoRA file.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, replace

from app.schemas.scene_image import ScenePrompt

# In one picture. Others are described by their appearance.
MAX_LORAS = 6
# In characters. The translator shortens a long appearance, but here it is added as it is.
MAX_APPEARANCE = 300
# Beside a trigger word, to keep hair and eyes from ending up on someone else.
MAX_ANCHORS = 120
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
    clothing: str = ""


def has_lora(cast: Sequence[CastEntry]) -> bool:
    return any(entry.lora for entry in cast)


def with_available(cast: Sequence[CastEntry], names: Iterable[str]) -> list[CastEntry]:
    """Keep only the LoRAs that can be loaded, under the names the image server has for them.

    ComfyUI on Windows lists files in folders with backslashes, which a sheet may not use.
    """
    server = {name.replace("\\", "/"): name for name in names}
    checked = []
    for entry in cast:
        if lora := entry.lora:
            name = server.get(lora.name.replace("\\", "/"))
            # With a weight of 0 it would do nothing, so its trigger word would mean nothing.
            usable = replace(lora, name=name) if name and lora.weight else None
            entry = replace(entry, lora=usable)
        checked.append(entry)
    return checked


def choose_loras(characters: Sequence[ResolvedCharacter]) -> list[Lora]:
    """The LoRAs to load for a picture, each file once, in the order of the reply."""
    chosen: dict[str, Lora] = {}
    for item in characters:
        if item.lora:
            chosen.setdefault(item.lora.name, item.lora)
    return list(chosen.values())[:MAX_LORAS]


def _shortened(appearance: str, limit: int = MAX_APPEARANCE) -> str:
    text = " ".join(_usual_clothes.sub("", appearance).split()).strip(" ,;")
    if len(text) <= limit:
        return text
    # At the end of a tag, or else of a word.
    cut = text[: limit + 1]
    end = cut.rfind(",") if "," in cut else cut.rfind(" ")
    return cut[: end if end > 0 else limit]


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
                clothing=item.clothing,
            )
        )
    return resolved


def _rating_tag(wanted: str, campaign_rating: str) -> str:
    """The translator's rating of the picture, within what the campaign allows."""
    wanted = wanted.strip().casefold().removeprefix("rating:")
    allowed = ("sensitive", "questionable", "explicit")
    if campaign_rating in ("nsfw", "explicit") and wanted in allowed:
        return f"rating:{wanted}"
    return "rating:general"


def with_trigger(lora: Lora, appearance: str) -> str:
    """The trigger word and a short part of the appearance."""
    return ", ".join(filter(None, (lora.trigger, _shortened(appearance, MAX_ANCHORS))))


def _looks(character: ResolvedCharacter, loaded: Collection[str]) -> str:
    lora = character.lora
    if lora and lora.name in loaded and lora.trigger:
        return with_trigger(lora, character.appearance)
    return character.appearance


def flatten(
    scene: ScenePrompt,
    characters: Sequence[ResolvedCharacter],
    *,
    rating: str,
    loaded: Collection[str] = (),
) -> str:
    """One line of tags, for a workflow with a single prompt.

    Those whose LoRA is among the loaded files get its trigger word and a short part of their
    appearance. Others, and those whose LoRA has none, are described by their appearance. Each
    person's looks come before what they wear and do.
    """
    setting = scene.scene
    parts = [scene.count, _rating_tag(scene.rating, rating)]
    for item in characters:
        parts += [_looks(item, loaded), item.clothing, item.action]
    parts += [setting.place, setting.lighting, setting.mood, setting.background]
    text = ", ".join(" ".join(part.split()) for part in parts if part.strip())
    return _label.sub(r"\1", text)
