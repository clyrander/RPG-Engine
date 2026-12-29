"""Structured replies of the prompt translator, and who they are about."""

from __future__ import annotations

import json

import pytest

from app.errors import LlmError
from app.schemas.scene_image import ScenePrompt
from app.services.image_cast import MAX_APPEARANCE, CastEntry, Lora, flatten, resolve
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
        "1girl, 1boy, rating:explicit, holding lantern, Elf, silver hair., sitting, "
        "burned hands, old guard, spear, stone quay, moonlight"
    )


@pytest.mark.parametrize(
    ("campaign", "wanted", "tag"),
    [
        ("general", "explicit", "general"),
        ("sensitive", "questionable", "general"),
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
