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
# Actions that tell that one of two people is above the other.
_on_top = re.compile(r"\b(riding|straddling|on top)\b")
_lying = re.compile(r"\blying\b")
# The parts of the picture as left, top, right and bottom, from 0 to 1. Neighbors overlap.
SIDE_BY_SIDE = ((0.0, 0.0, 0.55, 1.0), (0.45, 0.0, 1.0, 1.0))
STACKED = ((0.0, 0.0, 1.0, 0.575), (0.0, 0.425, 1.0, 1.0))
COLUMNS = ((0.0, 0.0, 0.4, 1.0), (0.3, 0.0, 0.7, 1.0), (0.6, 0.0, 1.0, 1.0))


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


@dataclass(frozen=True)
class Zone:
    """The tags of one person, and their part of the picture, from 0 to 1."""

    text: str
    left: float
    top: float
    right: float
    bottom: float


@dataclass(frozen=True)
class RegionalPrompt:
    """A prompt for the whole picture without the people, and one for each of them."""

    base: str
    zones: tuple[Zone, ...]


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
    parts = _opening(scene, rating)
    for item in characters:
        parts += _person(item, loaded)
    return _line([*parts, *_surroundings(scene)])


def _opening(scene: ScenePrompt, rating: str) -> list[str]:
    return [scene.count, _rating_tag(scene.rating, rating)]


def _person(character: ResolvedCharacter, loaded: Collection[str]) -> list[str]:
    return [_looks(character, loaded), character.clothing, character.action]


def _surroundings(scene: ScenePrompt) -> list[str]:
    setting = scene.scene
    return [setting.place, setting.lighting, setting.mood, setting.background]


def _line(parts: Iterable[str]) -> str:
    text = ", ".join(" ".join(part.split()) for part in parts if part.strip())
    return _label.sub(r"\1", text)


def _stacked(characters: Sequence[ResolvedCharacter]) -> list[int] | None:
    """The positions of the upper and the lower of two people, if their actions tell."""
    if len(characters) != 2:
        return None
    actions = [item.action.casefold().replace("_", " ") for item in characters]
    above = [number for number, action in enumerate(actions) if _on_top.search(action)]
    if len(above) != 1 or not _lying.search(actions[1 - above[0]]):
        return None
    return [above[0], 1 - above[0]]


def regional(
    scene: ScenePrompt,
    characters: Sequence[ResolvedCharacter],
    *,
    rating: str,
    loaded: Collection[str] = (),
) -> RegionalPrompt | None:
    """The same tags as flatten(), with each person's in a part of the picture of their own.

    None unless two or three different people are seen and there is something to say of each.
    """
    ids = [name for item in scene.characters if (name := item.id.strip().casefold())]
    if len(characters) not in (2, 3) or len(set(ids)) != len(ids):
        return None
    texts = [_line(_person(item, loaded)) for item in characters]
    if not all(texts):
        return None
    boxes = COLUMNS if len(texts) == 3 else SIDE_BY_SIDE
    if order := _stacked(characters):
        boxes, texts = STACKED, [texts[number] for number in order]
    zones = tuple(Zone(text, *box) for text, box in zip(texts, boxes, strict=True))
    return RegionalPrompt(_line([*_opening(scene, rating), *_surroundings(scene)]), zones)
