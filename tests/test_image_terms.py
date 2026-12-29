"""Names and Swedish words that are swapped before the prompt translator."""

from __future__ import annotations

import unicodedata

import pytest

from app.services.image_terms import label_people, replace_names, translate_words


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("en yllekjol", "en wool skirt"),
        ("Yllekjolen, STÖVLAR", "wool skirt, boots"),
        ("kjol och bälte", "skirt och belt"),
        (unicodedata.normalize("NFD", "klänning"), "dress"),
        ("azurbl\u00e5 r\u00e5kristall pulserar", "azure raw crystal pulsing"),
        ("obsidiankupolen p\u00e5 krogen", "obsidian dome p\u00e5 tavern"),
        ("marmorkant, marmorbordet, marmortrappan", "marble edge, marble table, marble stairs"),
        ("karaff, krusen, br\u00e4nnvinet, bass\u00e4ngen", "carafe, mug, liquor, pool"),
        ("torking beard, vindsloft, vindskupan", "wiping beard, attic, attic room"),
        # Parts of other words, and words that are also English.
        ("skorsten, by the mantel, a rock", "skorsten, by the mantel, a rock"),
    ],
)
def test_swedish_clothes_become_english(text, expected):
    assert translate_words(text) == expected


def test_labels_say_only_what_the_look_does():
    people = [
        ("Ada", "tall woman, grey braid"),
        ("Bo", "gammal man"),
        ("Cilla", "young girl"),
        ("Dag", "red hair"),
        ("Eva", "woman dressed as a man"),
        ("ADA", "man"),
    ]
    assert label_people(people) == {
        "ada": "woman A",
        "bo": "man B",
        "cilla": "girl C",
        "dag": "person D",
        "eva": "person E",
    }
    assert len(set(label_people((f"n{i}", "") for i in range(60)).values())) == 60


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Captain Mira waves", "person A waves"),
        ("Mira's hat, Miras hatt, MIRA", "person A's hat, person A's hatt, person A"),
        ("captain mira waves", "person A waves"),
        ("Miranda and Örjan", "Miranda and person B"),
        # Will is also a word, and both of the Holms have that name.
        ("Will said he will go", "person C said he will go"),
        ("Holm, Tomas and Ada Holm", "Holm, person E and person D"),
        ("A quay", "A quay"),
    ],
)
def test_names_become_labels(text, expected):
    names = ["Captain Mira", "Örjan", "Will", "Ada Holm", "Tomas Holm", "A"]
    assert replace_names(text, label_people((name, "") for name in names)) == expected


def test_without_people_nothing_changes():
    assert replace_names("Fog.", {}) == "Fog."
