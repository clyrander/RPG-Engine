"""Who can be seen in a scene, and what Python adds for each of them to a structured reply of
the prompt translator. No database or network access here.

The translator only knows people by labels such as "woman A", so it never sees or chooses a
LoRA file.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterable, Sequence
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
# The other person in someone's own action, as in "against female" or "riding male". In the
# part of the picture of one person it would give them the other's features. Only at the end
# of what is said, so that "with female guard" stays.
_partner = re.compile(
    r"(?:(?<![^\W_])(?P<keep>on[ _]+top|from[ _]+(?:behind|below|beneath)"
    r"|rid(?:es|ing)|straddl(?:es|ing)|mount(?:s|ing)|hug(?:s|ging)|kiss(?:es|ing)"
    r"|embrac(?:es|ing)|cuddl(?:es|ing)|hold(?:s|ing)|grab(?:s|bing)|grip(?:s|ping)"
    r"|clutch(?:es|ing)|touch(?:es|ing)|caress(?:es|ing)|grop(?:es|ing)|lick(?:s|ing)"
    r"|suck(?:s|ing)|fuck(?:s|ing)|penetrat(?:es|ing)|pin(?:s|ning|ned)|carr(?:ies|ying)"
    r"|press(?:es|ing)|push(?:es|ing)|pull(?:s|ing)|lift(?:s|ing)|bend(?:s|ing))"
    r"(?:[ _]+of)?"
    r"|[ _]*(?<![^\W_])(?:against|with|beneath|underneath|under|below|behind|onto|on|into"
    r"|inside|over|towards?|to|at))"
    r"[ _]+(?:(?:a|an|the|his|her|their|another)[ _]+)?"
    rf"(?:{_NOUNS})(?:[ _]+(?:partner|lover))?"
    r"(?=\s*(?:$|[:)\]}])|[ _]+(?:and|while|as|down|up|over|close|tight|still|in[ _]+place"
    r"|against|from[ _]+behind)(?![^\W_]))",
    re.IGNORECASE,
)
# A field that the translator filled in to say that there is nothing to say.
_nothing = re.compile(
    r"(?:^|(?<=[(\[{,]))\s*(?:none|n/a)\s*\.?\s*(?=$|[,:)\]}])", re.IGNORECASE
)
# Ratings at which two people who touch are drawn from one prompt.
_INTIMATE = ("rating:questionable", "rating:explicit")
# Actions that entangle two people, even if they do not name the other.
_contact = re.compile(
    r"\b(?:kiss(?:es|ing)?|making out|embrac(?:es?|ing)|hug(?:s|ging)?(?! (?:(?:his|her) )?own)"
    r"|cuddl(?:es?|ing)|straddl(?:es?|ing)|thrust(?:s|ing)?|pinn(?:ing|ed)|grop(?:es?|ing)"
    r"|penetrat(?:es?|ing|ion)|fuck(?:s|ing)?|sex|missionary"
    rf"|(?:against|beneath|underneath) (?:(?:a|the|his|her|another) )?(?:{_NOUNS}))\b",
    re.IGNORECASE,
)
# Actions that tell that one of two people is above the other.
_on_top = re.compile(r"\b(riding|straddling|on top)\b")
_lying = re.compile(r"\blying\b")
_meeting = re.compile(
    r"\b(?:meet(?:s|ing) (?:his|her|their|the) thrusts?|arch(?:es|ing) (?:(?:his|her) )?back)\b"
)
_thrusting_up = re.compile(r"\bthrust(?:s|ing) up(?:wards?)?\b")
# Not where the picture is seen or lit from.
_from_under = re.compile(
    r"(?<!view )(?<!viewed )(?<!seen )(?<!shot )(?<!lit )(?<!light )(?<!lighting )"
    r"\bfrom (?:below|beneath)\b"
)
# Only at the start of a tag, as in "lying on his back", and not "hand on back".
_on_back = re.compile(
    r"[\W_]*(?:(?:lying|laying|lies|reclining|flat) )*on (?:(?:his|her|their) )?back\b(?! of)"
)
_cowgirl = re.compile(r"\bcowgirl\b(?! (?:hat|boots|outfit|costume|clothes|shirt))")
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
    """Remove labels, abstract phrases and tags such as "none" that the translator let
    through."""
    return _without(_nothing, _without(_abstract, strip_labels(text)))


def strip_partner(action: str) -> str:
    """Remove who it is done with from an action that has a part of the picture of its own."""
    return _without(_partner, action, lambda match: match["keep"] or "")


def _without(
    pattern: re.Pattern[str], text: str, replacement: Callable[[re.Match[str]], str] | str = ""
) -> str:
    """Replace in each tag, and drop a tag or a weight that is left without words."""
    kept = []
    for tag in split_tags(text):
        cleaned, found = pattern.subn(replacement, tag)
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
    return [sanitize(scene.count), _rating_tag(scene.rating, rating)]


def _person(character: ResolvedCharacter, loaded: Collection[str]) -> list[str]:
    return [_looks(character, loaded), sanitize(character.clothing), sanitize(character.action)]


def _surroundings(scene: ScenePrompt) -> list[str]:
    setting = scene.scene
    parts = (setting.place, setting.lighting, setting.mood, setting.background)
    return [sanitize(part) for part in parts]


def _line(parts: Iterable[str]) -> str:
    cleaned = (" ".join(strip_labels(part).split()) for part in parts)
    return ", ".join(filter(None, cleaned))


def _is_below(action: str) -> bool:
    """Whether the action is that of someone under another who is on top of them."""
    return bool(_thrusting_up.search(action)) or any(map(_on_back.match, split_tags(action)))


def _stacked(
    characters: Sequence[ResolvedCharacter], counts: Sequence[str]
) -> list[int] | None:
    """The positions of the upper and the lower of two people, if their actions tell.

    The counts are those of _count() for each of them.
    """
    if len(characters) != 2:
        return None
    actions = [item.action.casefold().replace("_", " ") for item in characters]
    on_top = [bool(_on_top.search(action)) for action in actions]
    above = {number for number in (0, 1) if on_top[number]}
    if len(above) != 1 or not _lying.search(actions[1 - min(above)]):
        above = set()
        for number, other in ((0, 1), (1, 0)):
            if on_top[other]:
                continue
            below = _is_below(actions[other])
            if on_top[number] and below:
                above.add(number)
            elif _meeting.search(actions[number]):
                if below or _from_under.search(actions[other]):
                    above.add(number)
        # Either of them may be given the name of the pose, which has the woman on top.
        if tagged := [number for number in (0, 1) if _cowgirl.search(actions[number])]:
            women = [number for number in (0, 1) if counts[number] == "1girl"]
            above.update(women if len(women) == 1 else tagged)
    if len(above) != 1:
        return None
    upper = above.pop()
    return [upper, 1 - upper]


def _count(label: str, appearance: str) -> str:
    """1girl or 1boy for one person, or nothing if that is not clear."""
    text = f"{label}, {appearance}"
    female, male = _female.search(text), _male.search(text)
    if bool(female) == bool(male):
        return ""
    return "1girl" if female else "1boy"


def _in_contact(characters: Sequence[ResolvedCharacter], counts: Sequence[str]) -> bool:
    """Whether the actions of two people tell that their bodies meet."""
    if _stacked(characters, counts):
        return True
    for item in characters:
        action = sanitize(item.action).replace("_", " ")
        # Only a verb or a pose done with the other, and not such as "looking at female".
        if _contact.search(action) or any(
            match["keep"] for tag in split_tags(action) for match in _partner.finditer(tag)
        ):
            return True
    return False


def regional(
    scene: ScenePrompt,
    characters: Sequence[ResolvedCharacter],
    *,
    rating: str,
    loaded: Collection[str] = (),
) -> RegionalPrompt | None:
    """The same tags as flatten(), with each person's in a part of the picture of their own.

    There, an action no longer says who it is done with, and with two or three people each
    part starts with 1girl or 1boy, if that is clear.

    None unless two to six different people are seen and there is something to say of each.
    Also None for two who touch in a questionable or explicit picture, as their bodies would
    merge where the parts meet.
    From four, the zones also say how to paint each person again. Their first text then has no
    trigger word, as the picture they are painted into is made without the LoRAs.
    """
    ids = [name for item in scene.characters if (name := item.id.strip().casefold())]
    number = len(characters)
    if not 2 <= number <= MAX_LORAS or len(set(ids)) != len(ids):
        return None
    two_step = number >= TWO_STEP_FROM
    first = () if two_step else loaded
    people = [replace(item, action=strip_partner(sanitize(item.action))) for item in characters]
    texts = [_line(_person(item, first)) for item in people]
    if not all(texts):
        return None
    counts = [
        _count(told.id, item.appearance)
        for item, told in zip(characters, scene.characters, strict=True)
    ]
    intimate = _rating_tag(scene.rating, rating) in _INTIMATE
    if number == 2 and intimate and _in_contact(characters, counts):
        return None
    if not two_step:
        texts = [_line([count, text]) for count, text in zip(counts, texts, strict=True)]
    if two_step:
        boxes = GRIDS[number]
    else:
        boxes = COLUMNS if number == 3 else SIDE_BY_SIDE
    zones = [Zone(text, *box) for text, box in zip(texts, boxes, strict=True)]
    if two_step:
        # Without the number of people and the background, which would add more to each part.
        rating_tag = _rating_tag(scene.rating, rating)
        around = [sanitize(scene.scene.place), sanitize(scene.scene.lighting)]
        for index, (item, count) in enumerate(zip(people, counts, strict=True)):
            detail = _line([count, rating_tag, *_person(item, loaded), *around])
            lora = item.lora if item.lora and item.lora.name in loaded else None
            zones[index] = replace(zones[index], detail=detail, lora=lora)
    # From the actions as they were, which may only tell the pose by naming the other.
    elif order := _stacked(characters, counts):
        zones = [Zone(texts[index], *box) for index, box in zip(order, STACKED, strict=True)]
    base = _line([*_opening(scene, rating), *_surroundings(scene)])
    return RegionalPrompt(base, tuple(zones))
