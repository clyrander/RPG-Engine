"""Structured replies of the prompt translator, and who they are about."""

from __future__ import annotations

import json

import pytest

from app.errors import LlmError
from app.schemas.scene_image import ScenePrompt
from app.services.image_cast import (
    COLUMNS,
    MAX_ANCHORS,
    MAX_APPEARANCE,
    MAX_LORAS,
    SIDE_BY_SIDE,
    STACKED,
    CastEntry,
    Lora,
    choose_loras,
    flatten,
    regional,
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


# --- Regional prompts --------------------------------------------------------

KAELEN = Lora("kaelen.safetensors", "kaelen_char", 0.8)
PAIR = [
    CastEntry("woman A", 1, "silver hair, blue eyes", LORA),
    CastEntry("man B", 2, "black hair, blue eyes", KAELEN),
]
LOADED = {LORA.name, KAELEN.name}


def split(*actions, cast=PAIR, **changes):
    people = [
        {"id": entry.label, "clothing": f"clothes {number}", "action": action}
        for number, (entry, action) in enumerate(zip(cast, actions, strict=True))
    ]
    reply = scene(characters=people, **changes)
    return regional(reply, resolve(reply, cast), rating="explicit", loaded=LOADED)


def boxes(prompt):
    return tuple((zone.left, zone.top, zone.right, zone.bottom) for zone in prompt.zones)


def test_the_people_are_split_from_the_rest_of_the_picture():
    prompt = split("holding lantern of woman A", "sitting")
    assert prompt.base == "1girl, 1boy, rating:explicit, stone quay, moonlight"
    assert [zone.text for zone in prompt.zones] == [
        "elara_char, silver hair, blue eyes, clothes 0, holding lantern of woman",
        "kaelen_char, black hair, blue eyes, clothes 1, sitting",
    ]
    assert boxes(prompt) == SIDE_BY_SIDE


@pytest.mark.parametrize("upper", ["riding", "Straddling him", "on top", "on_top, kissing"])
@pytest.mark.parametrize("first", [True, False])
def test_one_above_the_other_is_split_from_top_to_bottom(upper, first):
    actions = (upper, "lying on back") if first else ("lying on back", upper)
    prompt = split(*actions)
    assert boxes(prompt) == STACKED
    # The one above comes first, whatever the order of the reply.
    trigger = "elara_char" if first else "kaelen_char"
    assert prompt.zones[0].text.startswith(trigger)


@pytest.mark.parametrize(
    "actions",
    [
        ("riding a horse", "standing"),
        ("lying", "lying"),
        ("overriding, lying", "lying"),
        ("straddling", "on top, lying"),
        ("lying on top of blanket", "sitting"),
    ],
)
def test_without_clear_stacking_two_are_side_by_side(actions):
    assert boxes(split(*actions)) == SIDE_BY_SIDE


def test_three_people_get_columns_even_if_stacked():
    cast = [*PAIR, CastEntry("man C", 3, "red beard")]
    prompt = split("riding", "lying", "standing", cast=cast)
    assert boxes(prompt) == COLUMNS
    for zone, own in zip(prompt.zones, ("silver", "black", "red beard"), strict=True):
        others = {"silver", "black", "red beard"} - {own}
        assert own in zone.text and not any(other in zone.text for other in others)


@pytest.mark.parametrize(
    "ids",
    [["woman A"], ["woman A", "man B", "guard", "bard"], ["woman A", "Woman A "]],
)
def test_other_numbers_of_people_are_not_split(ids):
    reply = scene(characters=[{"id": name, "action": "standing"} for name in ids])
    assert regional(reply, resolve(reply, PAIR), rating="explicit") is None


def test_someone_with_nothing_to_say_is_not_given_a_part():
    reply = scene(characters=[{"id": "woman A"}, {"id": "stranger"}])
    assert regional(reply, resolve(reply, PAIR), rating="explicit") is None
