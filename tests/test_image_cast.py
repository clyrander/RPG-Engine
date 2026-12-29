"""Tidying of the translator's tags, and the LoRA of a portrait."""

from __future__ import annotations

import pytest

from app.services.image_cast import (
    MAX_ANCHORS,
    MAX_APPEARANCE,
    Lora,
    loadable,
    sanitize,
    shortened,
    strip_labels,
    with_trigger,
    without_crowd,
)

LORA = Lora("elara_v1.safetensors", "elara_char", 0.8)


@pytest.mark.parametrize(
    ("name", "server", "found"),
    [
        ("a.safetensors", ["a.safetensors"], "a.safetensors"),
        ("people/a.safetensors", ["people\\a.safetensors"], "people\\a.safetensors"),
        ("a.safetensors", ["b.safetensors"], None),
    ],
)
def test_a_lora_gets_the_name_the_server_has_for_it(name, server, found):
    lora = loadable(Lora(name, None, 1), server)
    assert (lora and lora.name) == found


def test_a_long_appearance_is_cut_at_a_tag():
    text = shortened(", ".join(["freckles"] * 100))
    assert len(text) <= MAX_APPEARANCE and text.endswith("freckles")


def test_beside_a_trigger_word_the_appearance_is_short_and_without_usual_clothes():
    text = with_trigger(LORA, "silver hair. Usually wears: green cloak." + " scar," * 80)
    assert text.startswith("elara_char, silver hair") and "cloak" not in text
    assert len(text) <= MAX_ANCHORS + len("elara_char, ")


@pytest.mark.parametrize(
    ("look", "expected"), [("1dwarf, 1boy", "1other, 1boy, dwarf"), ("2elves", "2others, elf")]
)
def test_a_count_by_kind_is_made_plain(look, expected):
    assert sanitize(look) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("holding female A, fog", "holding female, fog"),
        ("kissing Female B", "kissing Female"),
        ("female A/B, fog", "fog"),
        ("looking at male A/B", "looking at male"),
        ("hugging person A/person B", "hugging person"),
        ("controlsfemale B", "controls female"),
        ("person_A, fog, man B2.", "fog"),
        ("woman A's lantern", "woman's lantern"),
        # Not labels.
        ("human A-frame house", "human A-frame house"),
        ("man V-neck shirt", "man V-neck shirt"),
        ("female focus, 1boy", "female focus, 1boy"),
    ],
)
def test_labels_are_removed(raw, expected):
    assert strip_labels(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("breaks rhythm, fog", "fog"),
        ("straddling him while matching his rhythm", "straddling him"),
        ("matches rhythm", ""),
        ("matching her rhythm, sitting", "sitting"),
        ("loses control, losing control of herself, fog", "fog"),
        ("Reacts to the blow, fog", "fog"),
        ("gasping and reacting", "gasping"),
        ("lying, driving from beneath", "lying"),
        ("(reacting:1.2), fog", "fog"),
        ("(fog, reacting:1.2)", "(fog:1.2)"),
        # Literal, or only part of another word.
        ("riding a horse, driving a cart", "riding a horse, driving a cart"),
        ("chain reaction, (fog, mist:1.2)", "chain reaction, (fog, mist:1.2)"),
    ],
)
def test_abstract_phrases_are_removed(raw, expected):
    assert sanitize(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("none", ""),
        ("None.", ""),
        ("N/A, fog", "fog"),
        ("fog, none, quay", "fog, quay"),
        ("(none:1.2), fog", "fog"),
        ("(fog, n/a:1.2)", "(fog:1.2)"),
        ("none of them armed, nonetheless", "none of them armed, nonetheless"),
    ],
)
def test_tags_that_say_nothing_are_removed(raw, expected):
    assert sanitize(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("azurbl\u00e5 r\u00e5kristall pulserar, fog", "azure raw crystal pulsing, fog"),
        ("glow och mist, fog", "fog"),
        ("doppelg\u00e4nger, fog", "doppelg\u00e4nger, fog"),
    ],
)
def test_swedish_tags_are_removed(raw, expected):
    assert sanitize(raw) == expected


@pytest.mark.parametrize(
    ("tags", "expected"),
    [
        ("empty tavern, diverse crowd, patrons, candle", "empty tavern, candle"),
        ("obsidian dome, varied patrons, hooded crowd", "obsidian dome, hooded crowd"),
        ("secret chamber, varied hair colors, altar", "secret chamber, altar"),
        ("busy tavern, diverse crowd", "busy tavern, diverse crowd"),
    ],
)
def test_crowds_fit_the_place(tags, expected):
    assert [tag.strip() for tag in without_crowd(tags).split(",")] == expected.split(", ")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("marmor pool room", "marble pool room"),
        ("marmorkant, marmorbord, marmortrappan", "marble edge, marble table, marble stairs"),
        ("marmorpelare, fog", "fog"),
        ("marmoreal statue, marmoset", "marmoreal statue, marmoset"),
    ],
)
def test_marble_in_swedish_never_reaches_the_image_model(raw, expected):
    assert sanitize(raw) == expected
