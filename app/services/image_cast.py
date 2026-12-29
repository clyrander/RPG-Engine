"""Who can be seen in a scene, and what Python adds for each of them to a structured reply of
the prompt translator. No database or network access here.

The translator only knows people by labels such as "woman A", so it never sees or chooses a
LoRA file.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, replace
from itertools import pairwise

from app.schemas.scene_image import ScenePrompt
from app.services import image_terms

# In one picture. Others are described by their appearance.
MAX_LORAS = 6
# With an entry of their own in a structured reply.
MAX_PEOPLE = 6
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
    r"|receiv(?:es|ing)"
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
# Actions that always mean that two bodies meet, even if they do not name the other.
_CLOSE = (
    r"kiss(?:es|ing)?|making out|embrac(?:es?|ing)|hug(?:s|ging)?(?! (?:(?:his|her) )?own)"
    r"|cuddl(?:es?|ing)"
    rf"|pinn(?:ing|ed) (?:(?:(?:a|the|another) )?(?:{_NOUNS})|(?:him|her) down)"
    # Not "lying on top of blanket" or "on top of her bed".
    r"|(?:lying|laying) on top(?:(?! of\b)"
    rf"| of (?:(?:him|her|them)(?![ ](?!(?:and|while|as)\b)\w)"
    rf"|(?:(?:a|the|another) )?(?:{_NOUNS})))"
    r"|(?:driv(?:es|ing)|guid(?:es|ing)|control(?:s|ling)) (?:his|her|their) "
    r"(?:movements?|hips|pace)"
    rf"|(?:against|beneath|underneath) (?:(?:a|the|his|her|another) )?(?:{_NOUNS})"
)
_close = re.compile(rf"\b(?:{_CLOSE})\b", re.IGNORECASE)
# Also those that can be done alone, such as straddling a chair, so they only count in an
# intimate picture.
_contact = re.compile(
    rf"\b(?:{_CLOSE}|straddl(?:es?|ing)|thrust(?:s|ing)?|pinn(?:ing|ed)|grop(?:es?|ing)"
    r"|penetrat(?:es?|ing|ion)|fuck(?:s|ing)?|sex|missionary)\b",
    re.IGNORECASE,
)
# A tight crop, where two heads would be where the parts of the picture meet.
_tight = re.compile(
    r"\b(?:close[- _]?up|upper[ _]body|head[ _]?shot|face[ _]focus)\b", re.IGNORECASE
)
# What may show that a picture is more than clothed.
_revealing = re.compile(
    r"\b(?:nude|nudity|naked|topless|shirtless|bottomless|undress(?:ed|es|ing)?"
    r"|partially|partly|half[- ](?:dressed|naked)|unbutton(?:ed|ing)?|see[- ]through"
    r"|(?:bare|exposed)[ _](?:chest|breasts?|back|skin|thighs?|midriff|torso)|breasts?|nipples?"
    r"|open[ _](?:shirt|robe|dress|clothes)|skirt[ _]lift|lifted[ _]skirt|underwear"
    r"|panties|bra|lingerie|bikini|swimsuit|loincloth|towel|bath(?:ing|tub)?|bed|sex"
    r"|penetrat\w*|fuck\w*|straddl\w*|thrust\w*|grop\w*|cowgirl|missionary|fellatio|oral"
    r"|unclothed|no clothes|without clothes|scantily|pantyless|no bra|areolae?"
    r"|buttocks|anus|anal|genitals?|penis|cock|testicles|pussy|vagina|erection|cum"
    r"|ejaculat\w*|orgasm\w*|masturbat\w*|intercourse|blowjob|handjob|paizuri|fingering"
    r"|deepthroat|doggystyle|mating press|spread legs"
    r"|(?:lying|laying) on top|(?:driving|guiding|controlling) (?:his|her|their) "
    r"(?:movements?|hips|pace))\b",
    re.IGNORECASE,
)
# Coats, armor and weapons, in English for clothing tags and in either language for the story.
_GEAR = {
    kind: re.compile(rf"\b(?:{words})\b", re.IGNORECASE)
    for kind, words in {
        "coat": r"(?:over|trench|great)?coats?|jackets?|\w*rock(?:en|ar|arna)|\w*kapp(?:a|an|or)",
        "cloak": r"cloaks?|capes?|\w*mantel(?:n)?|\w*mantlar\w*",
        "armor": r"armou?r(?:ed)?|chain ?mail|breast ?plate|pauldrons?|vambraces|bracers"
        r"|gauntlets|fur shoulders|\w*rustning\w*|ringbrynj\w*|bröstplåt\w*",
        "weapon": r"\w*swords?|daggers?|(?:battle|hand)?ax(?:es?)?|rapiers?"
        r"|(?:long|short|cross)?bows?|spears?|kni(?:fe|ves)|maces?|(?:war ?)?hammers?|staff"
        r"|weapons?|\w*svärd\w*|\w*dolk\w*|\w*yx(?:a|an|or)|rapir\w*|(?:pil)?båge(?:n)?"
        r"|armborst\w*|spjut\w*|kniv\w*|\w*hammar\w*|stav(?:en)?|vapen\w*|vapnet",
    }.items()
}
# Only of the person's own action, so that someone guarding the door keeps their armor.
_in_bed = re.compile(r"\b(?:in|on) (?:(?:a|the|his|her|their) )?bed\b", re.IGNORECASE)
# Tags that are Swedish, by their letters or by words that are not also English.
_swedish = re.compile(
    r"[åäö]|\b(?:och|inte|eller|utan|ett|mellan|bredvid|pulserar|glimmar|glittrar"
    r"|ligger|krog|kropp|ansikte|kristall|marmor(?!eal)\w*"
    r"|tork(?:a|ar|ade|ande|ing)|vind(?:sloft|skup)\w*)\b",
    re.IGNORECASE,
)
# English all the same.
_loanwords = re.compile(r"doppelgänger|jäger|äther\w*", re.IGNORECASE)
# Kinds that a translator may count as if they were 1girl or 1boy, as in "1dwarf".
_species_count = re.compile(
    r"\s*(\d+)\+?[ _]*(dwarf|dwarves|elf|elves|half-orc|orc|tiefling|halfling|gnome|human"
    r"|goblin|dragonborn)s?\s*",
    re.IGNORECASE,
)
_count_tag = re.compile(r"\s*(\d+)\+?(girl|boy|other)s?\s*")
# A count that says nothing of who it is, as in "5people".
_vague_count = re.compile(
    r"\s*\d+\+?[ _]*(?:people|persons?|characters?|adults?|figures?)\s*", re.IGNORECASE
)
# Said of a place that has people in the picture after all.
_no_people = re.compile(r"\s*no (?:patrons|people|crowd|humans)\s*", re.IGNORECASE)
_emptiness = re.compile(
    r"\b(?:empty|deserted) (?=(?:\w+ )?(?:tavern|inn|bar|room|hall|street|chamber|dome"
    r"|square|market|temple)\b)",
    re.IGNORECASE,
)
# Filler for a public place, which does not belong in a closed or secret one.
_filler = re.compile(
    r"\W*(?:clothed )?(?:(?:diverse|varied) (?:crowd|patrons)"
    r"|varied (?:hair colou?rs|skin tones|species))[\W\d]*",
    re.IGNORECASE,
)
_crowd = re.compile(
    r"\b(?:crowd(?:ed)?|patrons|bystanders|onlookers|audience|people in (?:the )?background"
    r"|varied (?:hair colou?rs|skin tones|species))\b",
    re.IGNORECASE,
)
_nobody = re.compile(
    r"\b(?:(?:empty|deserted|abandoned) (?:\w+ )?(?:tavern|inn|bar|room|hall|street|chamber"
    r"|dome|square|market|temple)|no (?:patrons|people|crowd))\b",
    re.IGNORECASE,
)
_secluded = re.compile(
    r"\b(?:(?:secret|hidden|sealed|private|locked) (?:\w+ )?(?:room|chamber|sanctum|vault"
    r"|dome|hall|study|cellar)|obsidian (?:dome|chamber|sanctum|vault))\b",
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

ROW_OVERLAP = 0.025


def _row(number: int) -> tuple[tuple[float, float, float, float], ...]:
    """Tall parts side by side. Neighbors overlap only a little, so bodies stay apart."""
    width = (1 + (number - 1) * ROW_OVERLAP) / number
    step = width - ROW_OVERLAP
    return tuple(
        (round(n * step, 4), 0.0, round(n * step + width, 4), 1.0) for n in range(number)
    )


COLUMNS = _row(3)
# For four and five people, in a wide picture.
ROW_FOUR = _row(4)
ROW_FIVE = _row(5)
# Six would be too narrow in one row.
GRID_SIX = tuple(
    (left, top, right, bottom)
    for top, bottom in ((0.0, 0.55), (0.45, 1.0))
    for left, right in ((0.0, 0.4), (0.3, 0.7), (0.6, 1.0))
)
GRIDS = {4: ROW_FOUR, 5: ROW_FIVE, 6: GRID_SIX}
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
    # Named in what is said, but not there.
    talked_of: bool = False
    # Whether the scene is a bath, and the kinds of gear that the story tells of.
    bath: bool = False
    gear: frozenset[str] = frozenset()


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
    """Remove labels, abstract phrases, Swedish tags and tags such as "none" that the
    translator let through, and count other kinds as 1other. Known Swedish words are
    swapped for English ones first."""
    text = image_terms.translate_words(text)
    text = _without(_nothing, _without(_abstract, strip_labels(text)))
    kept = [tag for tag in split_tags(text) if not _swedish.search(_loanwords.sub("", tag))]
    return _plain_counts(",".join(kept).strip(" ,"))


def _plain_counts(text: str) -> str:
    """Turn a tag such as "1dwarf" into 1other and dwarf."""
    tags = split_tags(text)
    if not any(map(_species_count.fullmatch, tags)):
        return text
    totals: dict[str, int] = {}
    rest = []
    for tag in tags:
        if match := _species_count.fullmatch(tag):
            totals["other"] = totals.get("other", 0) + int(match[1])
            kind = match[2].lower()
            rest.append({"dwarves": "dwarf", "elves": "elf"}.get(kind, kind))
        elif match := _count_tag.fullmatch(tag):
            totals[match[2]] = totals.get(match[2], 0) + int(match[1])
        else:
            rest.append(tag.strip())
    return ", ".join([*(_counted(kind, number) for kind, number in totals.items()), *rest])


def _counted(kind: str, number: int) -> str:
    return f"{number}{kind}{'s' if number > 1 else ''}"


def without_crowd(tags: str, setting: str | None = None) -> str:
    """Remove crowd tags that clash with the setting, which is the tags themselves if not
    given: all of them in an empty place, and only the filler in a closed or secret one."""
    setting = tags if setting is None else setting
    kept = split_tags(tags)
    if _nobody.search(setting):
        kept = [tag for tag in kept if _nobody.search(tag) or not _crowd.search(tag)]
    elif _secluded.search(setting):
        kept = [tag for tag in kept if not _filler.fullmatch(tag)]
    return ",".join(kept).strip(" ,")


def left_out(scene: ScenePrompt, cast: Sequence[CastEntry]) -> list[str]:
    """The labels of a cast of two or more that a reply neither shows nor calls absent."""
    there = [entry for entry in cast if not entry.talked_of]
    if len(there) < 2 or len(scene.characters) >= MAX_PEOPLE:
        return []
    said = [item.id for item in scene.characters] + scene.absent
    named = {name.strip().casefold() for name in said}
    return [entry.label for entry in there if entry.label.casefold() not in named]


def gear_in(text: str) -> frozenset[str]:
    """The kinds of coats, armor and weapons that a text tells of."""
    return frozenset(kind for kind, pattern in _GEAR.items() if pattern.search(text))


def without_usual_clothes(appearance: str) -> str:
    return _usual_clothes.sub("", appearance).strip(" \n,;")


def without_talked_of(scene: ScenePrompt, cast: Sequence[CastEntry]) -> ScenePrompt:
    """Remove those who are only talked about, and count the others again."""
    known = {entry.label.casefold(): entry for entry in cast}
    kept, counts = [], Counter[str]()
    for item in scene.characters:
        entry = known.get(item.id.strip().casefold())
        if entry and entry.talked_of:
            continue
        kept.append(item)
        one = _count(item.id, entry.appearance if entry else item.action)
        counts[one[1:] or "other"] += 1
    if len(kept) == len(scene.characters):
        return scene
    count = ", ".join(_counted(*item) for item in counts.items())
    return scene.model_copy(update={"characters": kept, "count": count})


def without_gear(scene: ScenePrompt, cast: Sequence[CastEntry]) -> ScenePrompt:
    """Take coats, armor and weapons off those of the cast who are in a bath or a bed, unless
    the story tells of them. A translator tends to copy what someone usually wears. Nobody is
    undressed: clothing that would be empty becomes "clothed"."""
    known = {entry.label.casefold(): entry for entry in cast}
    people = []
    for item in scene.characters:
        entry = known.get(item.id.strip().casefold())
        if entry and (entry.bath or _in_bed.search(item.action.replace("_", " "))):
            tags = split_tags(item.clothing)
            kept = [tag.strip() for tag in tags if not gear_in(tag) - entry.gear]
            if len(kept) < len(tags):
                clothing = ", ".join(filter(None, kept)) or "clothed"
                item = item.model_copy(update={"clothing": clothing})
        people.append(item)
    return scene.model_copy(update={"characters": people})


def tone_down(scene: ScenePrompt) -> ScenePrompt:
    """Call a questionable or explicit picture sensitive if everyone is clothed and no known
    word tells of more. A rating is never raised."""
    wanted = scene.rating.strip().casefold().removeprefix("rating:")
    if wanted not in ("questionable", "explicit"):
        return scene
    clothed = all(sanitize(item.clothing) for item in scene.characters)
    said = [text for item in scene.characters for text in (item.clothing, item.action)]
    said += scene.scene.model_dump().values()
    seen = ", ".join(said).replace("_", " ")
    if not scene.characters or not clothed or _revealing.search(seen):
        return scene
    return scene.model_copy(update={"rating": "sensitive"})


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
    parts = _opening(scene, characters, rating)
    for item in characters:
        parts += _person(item, loaded)
    line = without_crowd(_line([*parts, *_surroundings(scene)]))
    return _occupied(line) if characters else line


def _occupied(line: str) -> str:
    """An image model takes "empty room" to mean that nobody is there. Crowd tags are dropped
    by it first; see without_crowd()."""
    tags = (tag for tag in split_tags(line) if not _no_people.fullmatch(tag))
    return ",".join(_emptiness.sub("", tag) for tag in tags).strip(" ,")


def _solo_counts(scene: ScenePrompt, characters: Sequence[ResolvedCharacter]) -> list[str]:
    return [
        _count(told.id, item.appearance)
        for item, told in zip(characters, scene.characters, strict=True)
    ]


def _opening(
    scene: ScenePrompt, characters: Sequence[ResolvedCharacter], rating: str
) -> list[str]:
    """The count and the rating. A count by kind or of "people", as in "1dwarf" or "5people",
    is made anew from the people if it is clear who is a girl and who a boy."""
    count = sanitize(scene.count)
    unclear = any(
        _species_count.fullmatch(tag) or _vague_count.fullmatch(tag)
        for tag in split_tags(scene.count)
    )
    if unclear and len(characters) == len(scene.characters):
        solo = _solo_counts(scene, characters)
        if solo and all(solo):
            totals = Counter(one[1:] for one in solo)
            kinds = [tag.strip() for tag in split_tags(count) if not tag.strip()[:1].isdigit()]
            count = ", ".join([*(_counted(*item) for item in totals.items()), *kinds])
    return [count, _rating_tag(scene.rating, rating)]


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


def _would_merge(
    scene: ScenePrompt,
    characters: Sequence[ResolvedCharacter],
    counts: Sequence[str],
    intimate: bool,
) -> bool:
    """Whether two people are too close to have a part of the picture each."""
    actions = [sanitize(item.action).replace("_", " ") for item in characters]
    seen = [*actions, *(item.clothing for item in characters), *scene.scene.model_dump().values()]
    if _tight.search(", ".join([scene.count, *seen])):
        return True
    if intimate and _in_contact(characters, counts):
        return True
    return not _stacked(characters, counts) and any(map(_close.search, actions))


def regional(
    scene: ScenePrompt,
    characters: Sequence[ResolvedCharacter],
    *,
    rating: str,
    loaded: Collection[str] = (),
) -> RegionalPrompt | None:
    """The same tags as flatten(), with each person's in a part of the picture of their own.

    There, an action no longer says who it is done with, and each part starts with 1girl or
    1boy, if that is clear. With three or more, it is a wide shot unless the crop is tight.

    None unless two to six different people are seen and there is something to say of each.
    Also None for two whose bodies would merge where the parts meet: in a tight crop, when they
    touch in a questionable or explicit picture, and at any rating when they clearly hold each
    other and neither is told to be above the other.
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
    counts = _solo_counts(scene, characters)
    intimate = _rating_tag(scene.rating, rating) in _INTIMATE
    if number == 2 and _would_merge(scene, characters, counts, intimate):
        return None
    opening = _opening(scene, characters, rating)
    solo = counts
    # A kind that was counted, as in "1dwarf", belongs to one person and not to all.
    if any(map(_species_count.fullmatch, split_tags(scene.count))):
        solo = [count or "1other" for count in counts]
        opening[0] = ",".join(
            tag
            for tag in split_tags(opening[0])
            if tag.strip()[:1].isdigit()
            or not any(re.search(rf"\b{re.escape(tag.strip())}\b", t, re.I) for t in texts)
        )
    texts = [_line([count, text]) for count, text in zip(solo, texts, strict=True)]
    seen = [scene.count, *scene.scene.model_dump().values()]
    seen += [text for item in characters for text in (item.clothing, item.action)]
    if number >= 3 and not _tight.search(", ".join(seen).replace("_", " ")):
        opening.append("wide shot")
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
            alone = "solo" if count else ""
            detail = _line([count, alone, rating_tag, *_person(item, loaded), *around])
            lora = item.lora if item.lora and item.lora.name in loaded else None
            zones[index] = replace(zones[index], detail=_occupied(detail), lora=lora)
    # From the actions as they were, which may only tell the pose by naming the other.
    elif order := _stacked(characters, counts):
        zones = [Zone(texts[index], *box) for index, box in zip(order, STACKED, strict=True)]
    surroundings = _surroundings(scene)
    base = _occupied(without_crowd(_line([*opening, *surroundings]), _line(surroundings)))
    return RegionalPrompt(base, tuple(zones))
