"""Tidying of the translator's image tags, and the LoRA of a portrait. No database or
network access here.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from itertools import pairwise

from app.services import image_terms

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
# A field that the translator filled in to say that there is nothing to say.
_nothing = re.compile(
    r"(?:^|(?<=[(\[{,]))\s*(?:none|n/a)\s*\.?\s*(?=$|[,:)\]}])", re.IGNORECASE
)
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


@dataclass(frozen=True)
class Lora:
    name: str
    trigger: str | None
    weight: float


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


def loadable(lora: Lora, names: Iterable[str]) -> Lora | None:
    """The LoRA under the name the image server has for it, or None if it has none.

    ComfyUI on Windows lists files in folders with backslashes, which a sheet may not use.
    """
    server = {name.replace("\\", "/"): name for name in names}
    name = server.get(lora.name.replace("\\", "/"))
    return replace(lora, name=name) if name else None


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


def shortened(appearance: str, limit: int = MAX_APPEARANCE) -> str:
    text = " ".join(_usual_clothes.sub("", appearance).split()).strip(" ,;")
    if len(text) <= limit:
        return text
    # At the end of a tag, or else of a word.
    cut = text[: limit + 1]
    end = cut.rfind(",") if "," in cut else cut.rfind(" ")
    return cut[: end if end > 0 else limit]


def with_trigger(lora: Lora, appearance: str) -> str:
    """The trigger word and a short part of the appearance."""
    return ", ".join(filter(None, (lora.trigger, shortened(appearance, MAX_ANCHORS))))
