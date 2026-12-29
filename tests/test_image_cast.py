"""Structured replies of the prompt translator, and who they are about."""

from __future__ import annotations

import json

import pytest

from app.errors import LlmError
from app.schemas.scene_image import ScenePrompt
from app.services.image_cast import (
    MAX_ANCHORS,
    MAX_APPEARANCE,
    MAX_LORAS,
    CastEntry,
    Lora,
    choose_loras,
    flatten,
    resolve,
    with_available,
)
from app.services.llm_parser import parse_scene

LORA = Lora("elara_v1.safetensors", "elara_char", 0.8)
CAST = [
    CastEntry("woman A", 3, "Elf, silver hair. Usually wears: green cloak.", LORA),
    CastEntry("man B", None, "burned hands"),
]
REPLY = {
    "count": "1girl, 1boy",
    "rating": "explicit",
    "scene": {"place": "stone quay", "lighting": "moonlight", "mood": None},
    "characters": [
        {"id": "Woman A", "action": "holding lantern"},
        {"id": "man B", "action": "sitting"},
        {"id": "guard", "action": "old guard, spear"},
    ],
}


def scene(**changes) -> ScenePrompt:
    return ScenePrompt.model_validate(REPLY | changes)


def test_labels_are_matched_to_the_cast():
    elara, man, guard = resolve(scene(), CAST)
    assert (elara.character_id, elara.lora, elara.appearance) == (3, LORA, "Elf, silver hair.")
    assert (man.character_id, man.lora, man.appearance) == (None, None, "burned hands")
    assert (guard.character_id, guard.lora, guard.appearance) == (None, None, "")


def test_flattened_prompt_describes_everyone_without_trigger_words():
    line = flatten(scene(), resolve(scene(), CAST), rating="explicit")
    assert line == (
        "1girl, 1boy, rating:explicit, Elf, silver hair., holding lantern, burned hands, "
        "sitting, old guard, spear, stone quay, moonlight"
    )


def test_a_loaded_lora_gives_its_trigger_word_and_the_appearance():
    characters = resolve(scene(), CAST)
    line = flatten(scene(), characters, rating="explicit", loaded={LORA.name})
    assert "elara_char, Elf, silver hair., holding lantern, burned hands, sitting" in line
    assert "green cloak" not in line


def test_a_clothed_kiss_keeps_everyone_dressed():
    people = [
        {"id": "woman A", "clothing": "clothed, white robe", "action": "kissing"},
        {"id": "man B", "clothing": "clothed, leather coat", "action": "embracing"},
    ]
    reply = scene(rating="sensitive", characters=people)
    line = flatten(reply, resolve(reply, CAST), rating="explicit", loaded={LORA.name})
    assert line == (
        "1girl, 1boy, rating:sensitive, elara_char, Elf, silver hair., clothed, white robe, "
        "kissing, burned hands, clothed, leather coat, embracing, stone quay, moonlight"
    )


def test_the_appearance_beside_a_trigger_word_is_cut_short():
    cast = [CastEntry("woman A", 1, ", ".join(["freckles"] * 100), LORA)]
    line = flatten(scene(), resolve(scene(), cast), rating="explicit", loaded={LORA.name})
    anchors = line.split("elara_char, ")[1].split(", holding lantern")[0]
    assert len(anchors) <= MAX_ANCHORS
    assert set(anchors.split(", ")) == {"freckles"}


def test_without_a_trigger_word_the_appearance_stays():
    cast = [CastEntry("woman A", 3, "silver hair", Lora("a.safetensors", None, 0.8))]
    line = flatten(scene(), resolve(scene(), cast), rating="explicit", loaded={"a.safetensors"})
    assert "silver hair" in line


@pytest.mark.parametrize(
    ("name", "server", "weight", "expected"),
    [
        ("a.safetensors", ["a.safetensors"], 0.8, "a.safetensors"),
        ("people/a.safetensors", ["people\\a.safetensors"], 0.8, "people\\a.safetensors"),
        ("a.safetensors", ["b.safetensors"], 0.8, None),
        ("a.safetensors", [], 0.8, None),
        ("a.safetensors", ["a.safetensors"], 0, None),
    ],
)
def test_only_loras_that_can_be_loaded_are_kept(name, server, weight, expected):
    cast = [CastEntry("woman A", 3, "silver hair", Lora(name, "elara_char", weight))]
    (entry,) = with_available(cast, server)
    assert (entry.lora and entry.lora.name) == expected
    assert (entry.label, entry.appearance) == ("woman A", "silver hair")


def test_six_loras_at_most_and_each_file_once():
    # The first two share a file, so eight people have seven files.
    files = [0, 0, 1, 2, 3, 4, 5, 6]
    cast = [
        CastEntry(f"woman {n}", n, f"look {n}", Lora(f"{file}.safetensors", f"word{file}", 0.8))
        for n, file in enumerate(files)
    ]
    people = [{"id": entry.label, "action": "standing"} for entry in cast]
    reply = scene(characters=people)
    characters = resolve(reply, cast)
    loras = choose_loras(characters)
    assert [lora.name for lora in loras] == [f"{n}.safetensors" for n in range(MAX_LORAS)]

    loaded = {lora.name for lora in loras}
    line = flatten(reply, characters, rating="general", loaded=loaded)
    assert "word5" in line and "look 7" in line
    assert "word6" not in line and "look 6" in line


@pytest.mark.parametrize(
    ("campaign", "wanted", "tag"),
    [
        ("general", "explicit", "general"),
        ("sensitive", "questionable", "general"),
        ("general", "sensitive", "general"),
        ("sensitive", "sensitive", "general"),
        ("nsfw", "sensitive", "sensitive"),
        ("explicit", "rating:sensitive", "sensitive"),
        ("nsfw", "rating:questionable", "questionable"),
        ("explicit", "extreme", "general"),
        ("explicit", "", "general"),
    ],
)
def test_the_campaign_limits_the_rating(campaign, wanted, tag):
    line = flatten(scene(rating=wanted), [], rating=campaign)
    assert line.split(", ")[2] == f"rating:{tag}"


def test_a_long_appearance_is_cut_at_a_tag():
    cast = [CastEntry("woman A", 1, ", ".join(["freckles"] * 100), LORA)]
    appearance = resolve(scene(), cast)[0].appearance
    assert len(appearance) <= MAX_APPEARANCE and appearance.endswith("freckles")


@pytest.mark.parametrize(
    "raw",
    [
        json.dumps(REPLY),
        f"<think>{{\"characters\": []}}</think>```json\n{json.dumps(REPLY)}\n```",
        json.dumps(REPLY)[:-1] + ",}",
    ],
)
def test_structured_replies_are_read(raw):
    assert parse_scene(raw) == scene()


@pytest.mark.parametrize("raw", ["1girl, fog", "{fog, mist}, quay", "<think>{\"a\": 1}"])
def test_a_line_of_tags_is_not_structured(raw):
    assert parse_scene(raw) is None


@pytest.mark.parametrize(
    "raw",
    [
        json.dumps(REPLY)[:60],
        '{"prompt": "fog"}',
        '{"characters": "woman A"}',
        '{"characters": []}',
    ],
)
def test_broken_json_is_refused(raw):
    with pytest.raises(LlmError):
        parse_scene(raw)
