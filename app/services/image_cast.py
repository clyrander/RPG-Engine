"""Who can be seen in a scene, and what Python adds for each of them to a structured reply of
the prompt translator. No database or network access here.

The translator only knows people by labels such as "woman A", so it never sees or chooses a
LoRA file.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, replace
from itertools import pairwise

from app.schemas.scene_image import ScenePrompt

# In one picture. Others are described by their appearance.
MAX_LORAS = 6
# In characters. The translator shortens a long appearance, but here it is added as it is.
MAX_APPEARANCE = 300
# Beside a trigger word, to keep hair and eyes from ending up on someone else.
MAX_ANCHORS = 120
# What someone usually has on may not fit the scene, which only the translator can tell.
_usual_clothes = re.compile(r"usually wears:[^.\n]*\.?", re.IGNORECASE)
# The labels of image_terms.label_people(), which the image model does not understand. A
# translator may join two, as in "female A/B", or run one into the word before it.
_NOUNS = "female|male|woman|man|girl|boy|person"
_LETTER = r"[A-Z]\d*(?![\w-])"
_label = re.compile(
    # Only the longer words are looked for inside another, as "human" ends in "man".
    r"(?:\b|(?<=[^\W\d_])(?=(?i:female|male|woman|person)))"
    rf"((?i:{_NOUNS}))[ _]{_LETTER}(?:\s*/\s*(?:(?i:{_NOUNS})[ _])?{_LETTER})*"
)
# Phrases that say nothing of what is seen, and confuse the image model. The rest of their tag
# goes with them, and a word that joined them to what came before.
_abstract = re.compile(
    r"(?:\b(?:and|while|as|then|but|is|are)[ _]+)*"
    r"\b(?:(?:break(?:s|ing)?|match(?:es|ing)?)[ _]+(?:(?:his|her|their|the)[ _]+)?rhythm"
    r"|los(?:es?|ing)[ _]+(?:(?:his|her|their)[ _]+)?control"
    r"|react(?:s|ing)"
    r"|driving[ _]+(?:up[ _]+)?from[ _]+(?:beneath|below))\b"
    r"[^,()\[\]{}:]*",
    re.IGNORECASE,
)
# What is left of a weighted tag without its words.
_weight_only = re.compile(r"[()\[\]{},\s]|:[\d.]+")
# A comma inside brackets with nothing left on one side of it.
_stray_comma = re.compile(r"(?<=[(\[{])\s*,\s*|\s*,\s*(?=[:)\]}])")
# Escaped brackets, as in "saber \(fate\)", are a part of the tag.
_separator = re.compile(r"\\.|[()\[\]{},]")
_closing = {"(": ")", "[": "]", "{": "}"}
_female = re.compile(r"\b(woman|girl|female)\b", re.IGNORECASE)
_male = re.compile(r"\b(man|boy|male)\b", re.IGNORECASE)
# Actions that tell that one of two people is above the other.
_on_top = re.compile(r"\b(riding|straddling|on top)\b")
_lying = re.compile(r"\blying\b")
# The parts of the picture as left, top, right and bottom, from 0 to 1. Neighbors overlap.
SIDE_BY_SIDE = ((0.0, 0.0, 0.55, 1.0), (0.45, 0.0, 1.0, 1.0))
STACKED = ((0.0, 0.0, 1.0, 0.575), (0.0, 0.425, 1.0, 1.0))
COLUMNS = ((0.0, 0.0, 0.4, 1.0), (0.3, 0.0, 0.7, 1.0), (0.6, 0.0, 1.0, 1.0))
# For four to six people, row by row.
GRID_FOUR = tuple(
    (left, top, right, bottom)
    for top, bottom in ((0.0, 0.55), (0.45, 1.0))
    for left, right in ((0.0, 0.55), (0.45, 1.0))
)
GRID_SIX = tuple(
    (left, top, right, bottom)
    for top, bottom in ((0.0, 0.55), (0.45, 1.0))
    for left, _, right, _ in COLUMNS
)
# Three above, and two wider ones below.
GRID_FIVE = (*GRID_SIX[:3], *GRID_FOUR[2:])
GRIDS = {4: GRID_FOUR, 5: GRID_FIVE, 6: GRID_SIX}
# With this many people, each is painted again by themselves; see RegionalPrompt.two_step.
TWO_STEP_FROM = 4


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
    # For painting the person again by themselves, and the LoRA to do it with.
    detail: str = ""
    lora: Lora | None = None


@dataclass(frozen=True)
class RegionalPrompt:
    """A prompt for the whole picture without the people, and one for each of them."""

    base: str
    zones: tuple[Zone, ...]

    @property
    def two_step(self) -> bool:
        """Whether there are too many people to keep apart by their prompts alone."""
        return len(self.zones) >= TWO_STEP_FROM


def split_tags(text: str) -> list[str]:
    """Split at commas, but not inside brackets, as in (fog, mist:1.2)."""
    commas: list[int] = []
    # Each open bracket, and how many commas came before it.
    opened: list[tuple[str, int]] = []
    for match in _separator.finditer(text):
        found = match[0]
        if found == ",":
            commas.append(match.start())
        elif found in _closing:
            opened.append((_closing[found], len(commas)))
        elif opened and found == opened[-1][0]:
            # Only a pair hides its commas, so a bracket that is never closed does no harm.
            del commas[opened.pop()[1] :]
    edges = [-1, *commas, len(text)]
    return [text[start + 1 : end] for start, end in pairwise(edges)]


def _noun(match: re.Match[str]) -> str:
    before = match.string[: match.start()][-1:]
    return f" {match[1]}" if before.isalpha() else match[1]


def strip_labels(text: str) -> str:
    """Keep the word of each label, but drop a tag that is nothing but a label."""
    kept = (
        _label.sub(_noun, tag)
        for tag in split_tags(text)
        if not _label.fullmatch(tag.strip(" ."))
    )
    return ",".join(kept).strip(" ,")


def sanitize(text: str) -> str:
    """Remove labels and abstract phrases that the translator let through."""
    kept = []
    for tag in split_tags(strip_labels(text)):
        cleaned, found = _abstract.subn("", tag)
        if found:
            if not _weight_only.sub("", cleaned):
                continue
            cleaned = _stray_comma.sub("", cleaned).rstrip()
        kept.append(cleaned)
    return ",".join(kept).strip(" ,")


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
    return [_looks(character, loaded), sanitize(character.clothing), sanitize(character.action)]


def _surroundings(scene: ScenePrompt) -> list[str]:
    setting = scene.scene
    parts = (setting.place, setting.lighting, setting.mood, setting.background)
    return [sanitize(part) for part in parts]


def _line(parts: Iterable[str]) -> str:
    cleaned = (" ".join(strip_labels(part).split()) for part in parts)
    return ", ".join(filter(None, cleaned))


def _stacked(characters: Sequence[ResolvedCharacter]) -> list[int] | None:
    """The positions of the upper and the lower of two people, if their actions tell."""
    if len(characters) != 2:
        return None
    actions = [item.action.casefold().replace("_", " ") for item in characters]
    above = [number for number, action in enumerate(actions) if _on_top.search(action)]
    if len(above) != 1 or not _lying.search(actions[1 - above[0]]):
        return None
    return [above[0], 1 - above[0]]


def _count(label: str, appearance: str) -> str:
    """1girl or 1boy for one person, or nothing if that is not clear."""
    text = f"{label}, {appearance}"
    female, male = _female.search(text), _male.search(text)
    if bool(female) == bool(male):
        return ""
    return "1girl" if female else "1boy"


def regional(
    scene: ScenePrompt,
    characters: Sequence[ResolvedCharacter],
    *,
    rating: str,
    loaded: Collection[str] = (),
) -> RegionalPrompt | None:
    """The same tags as flatten(), with each person's in a part of the picture of their own.

    None unless two to six different people are seen and there is something to say of each.
    From four, the zones also say how to paint each person again. Their first text then has no
    trigger word, as the picture they are painted into is made without the LoRAs.
    """
    ids = [name for item in scene.characters if (name := item.id.strip().casefold())]
    number = len(characters)
    if not 2 <= number <= MAX_LORAS or len(set(ids)) != len(ids):
        return None
    two_step = number >= TWO_STEP_FROM
    first = () if two_step else loaded
    texts = [_line(_person(item, first)) for item in characters]
    if not all(texts):
        return None
    if two_step:
        boxes = GRIDS[number]
    else:
        boxes = COLUMNS if number == 3 else SIDE_BY_SIDE
    zones = [Zone(text, *box) for text, box in zip(texts, boxes, strict=True)]
    if two_step:
        # Without the number of people and the background, which would add more to each part.
        rating_tag = _rating_tag(scene.rating, rating)
        around = [sanitize(scene.scene.place), sanitize(scene.scene.lighting)]
        for index, (item, told) in enumerate(zip(characters, scene.characters, strict=True)):
            count = _count(told.id, item.appearance)
            detail = _line([count, rating_tag, *_person(item, loaded), *around])
            lora = item.lora if item.lora and item.lora.name in loaded else None
            zones[index] = replace(zones[index], detail=detail, lora=lora)
    elif order := _stacked(characters):
        zones = [Zone(texts[index], *box) for index, box in zip(order, STACKED, strict=True)]
    base = _line([*_opening(scene, rating), *_surroundings(scene)])
    return RegionalPrompt(base, tuple(zones))
