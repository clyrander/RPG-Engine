"""Swap names and Swedish words before the prompt translator, which may be a small model that
copies them into the image prompt. No database or network access here."""

from __future__ import annotations

import re
import string
import unicodedata
from collections import Counter
from collections.abc import Iterable, Mapping

from app.services.names import name_key

# As MIN_NAME_PART in prompt_service: shorter parts of a name are too common.
MIN_PART = 4
# English tags and the Swedish words for them. Words that are also English, such as "mantel"
# and "rock", are left out, as the story may be in either language.
CLOTHES: dict[str, tuple[str, ...]] = {
    "wool skirt": ("yllekjol", "yllekjolen", "yllekjolar"),
    "leather skirt": ("läderkjol", "läderkjolen"),
    "skirt": ("kjol", "kjolen", "kjolar"),
    "dress": ("klänning", "klänningen", "klänningar"),
    "linen shirt": ("linneskjorta", "linneskjortan"),
    "shirt": ("skjorta", "skjortan", "skjortor"),
    "wool sweater": ("ylletröja", "ylletröjan"),
    "sweater": ("tröja", "tröjan", "tröjor"),
    "tunic": ("tunika", "tunikan", "tunikor"),
    "vest": ("väst", "västen", "västar"),
    "corset": ("korsett", "korsetten"),
    "leather pants": ("läderbyxor", "läderbyxorna"),
    "pants": ("byxor", "byxorna"),
    "apron": ("förkläde", "förklädet"),
    "robe": ("kåpa", "kåpan", "kåpor"),
    "wool cloak": ("yllemantel", "yllemanteln"),
    "hooded cloak": ("kapuschongmantel", "huvmantel", "huvmanteln"),
    "cloak": ("manteln", "mantlar"),
    "hood": ("huva", "huvan", "kapuschong", "kapuschongen"),
    "shawl": ("sjal", "sjalen", "sjalar"),
    "veil": ("slöja", "slöjan"),
    "gloves": ("handskar", "handskarna"),
    "belt": ("bälte", "bältet", "bälten"),
    "leather boots": ("läderstövlar", "läderstövlarna"),
    "boots": ("stövlar", "stövlarna"),
    "shoes": ("skor", "skorna"),
    "leather armor": ("läderrustning", "läderrustningen"),
    "chainmail": ("ringbrynja", "ringbrynjan"),
    "armor": ("rustning", "rustningen", "rustningar"),
    "helmet": ("hjälm", "hjälmen", "hjälmar"),
    "shield": ("sköld", "skölden", "sköldar"),
    "sword": ("svärd", "svärdet", "svärden"),
}
# Other common words that translators have copied into the prompt.
WORDS: dict[str, tuple[str, ...]] = {
    "azure": ("azurblå", "azurblått"),
    "raw crystal": ("råkristall", "råkristallen"),
    "crystal": ("kristall", "kristallen", "kristaller"),
    "pulsing": ("pulserar", "pulserande"),
    "glinting": ("glimmar", "glittrar"),
    "obsidian dome": ("obsidiankupol", "obsidiankupolen"),
    "tavern": ("krog", "krogen"),
    "inn": ("värdshus", "värdshuset"),
    "ale": ("öl", "ölet"),
    "goblet": ("bägare", "bägaren", "bägarna"),
    "marble": ("marmor", "marmorn"),
    "marble floor": ("marmorgolv", "marmorgolvet"),
    "marble edge": ("marmorkant", "marmorkanten"),
    "marble table": ("marmorbord", "marmorbordet", "marmorborden"),
    "marble stairs": ("marmortrappa", "marmortrappan", "marmortrappor", "marmortrapporna"),
    "carafe": ("karaff", "karaffen"),
    "mug": ("krus", "kruset", "krusen"),
    "liquor": ("brännvin", "brännvinet"),
    "pool": ("bassäng", "bassängen", "bassängens"),
    "dwarf": ("dvärg", "dvärgen"),
    # "torking" is a translator's own mix of the two languages.
    "wiping": ("torkar", "torkande", "torking"),
    "attic": ("vindsloft", "vindsloftet"),
    "attic room": ("vindskupa", "vindskupan"),
}
# Words in an appearance that say who someone is. The age is never guessed from the others.
KINDS: dict[str, tuple[str, ...]] = {
    "woman": ("woman", "kvinna", "kvinnan"),
    "man": ("man", "mannen"),
    "girl": ("girl", "flicka", "flickan"),
    "boy": ("boy", "pojke", "pojken"),
    "female": ("female", "kvinnlig"),
    "male": ("male", "manlig"),
}

_english = {word: tag for tag, words in (CLOTHES | WORDS).items() for word in words}
_kind = {word: kind for kind, words in KINDS.items() for word in words}


def _words(words: Iterable[str]) -> str:
    """A pattern for any of the words, with the longest first."""
    return "|".join(map(re.escape, sorted(words, key=len, reverse=True)))


_known = re.compile(rf"(?<!\w)(?:{_words(_english)})(?!\w)", re.IGNORECASE)
_kinds = re.compile(rf"(?<!\w)(?:{_words(_kind)})(?!\w)", re.IGNORECASE)


def translate_words(text: str) -> str:
    """Swap known Swedish words, mostly for clothes, for English tags."""
    text = unicodedata.normalize("NFC", text)
    return _known.sub(lambda match: _english[match[0].lower()], text)


def label_people(people: Iterable[tuple[str, str]]) -> dict[str, str]:
    """A label such as "woman A" for each name, by name_key(). The first look of a name counts.

    Sheets have no gender, so without a word for it in the look it is "person A".
    """
    looks: dict[str, str] = {}
    for name, look in people:
        looks.setdefault(name_key(name), look)
    labels = {}
    for index, (key, look) in enumerate(looks.items()):
        kinds = {_kind[word.lower()] for word in _kinds.findall(look)}
        kind = kinds.pop() if len(kinds) == 1 else "person"
        turn, letter = divmod(index, len(string.ascii_uppercase))
        labels[key] = f"{kind} {string.ascii_uppercase[letter]}{turn or ''}"
    return labels


def replace_names(text: str, labels: Mapping[str, str]) -> str:
    """Put the labels in place of the names, and of longer parts that only one person has."""
    shared = Counter(part for key in labels for part in set(key.split()))
    aliases = dict(labels)
    for key, label in labels.items():
        for part in key.split():
            if len(part) >= MIN_PART and shared[part] == 1:
                aliases.setdefault(part, label)
    # A single letter would also be the word "A" or "I".
    names = [alias for alias in aliases if len(alias) > 1]
    if not names:
        return text

    def swap(match: re.Match[str]) -> str:
        name = match["name"]
        label = aliases.get(name_key(name))
        # Names such as Will and Rose are also words, and those are rarely capitalized.
        if label is None or (name[0].islower() and " " not in name):
            return match[0]
        return f"{label}'s" if match["genitive"] else label

    # "Mira's" and the Swedish "Miras" are also Mira.
    pattern = rf"(?<!\w)(?P<name>{_words(names)})(?P<genitive>['’]?s)?(?!\w)"
    return re.sub(pattern, swap, unicodedata.normalize("NFC", text), flags=re.IGNORECASE)
