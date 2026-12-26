from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from app.schemas.state import StateChanges
from app.services import rules_engine as rules

ABILITIES = {"STR": 8, "DEX": 14, "CON": 13, "INT": 10, "WIS": 12, "CHA": 18}


def create(call, name, class_name, **changes):
    body = {"name": name, "class_name": class_name, "abilities": ABILITIES} | changes
    return call("POST", "/characters", body, status=201)


def system_prompt(game) -> str:
    return json.loads(game.provider.requests[-1].content)["messages"][0]["content"]


def test_prompt_has_the_party_with_the_player_first(game, call):
    create(call, "Mira", "Fighter", role="companion", trust_note="Loyal")
    bard = create(call, "Örjan", "Bard", level=4, visual_prompt="red hair")
    call("PATCH", f"/characters/{bard['id']}", {"hp_current": 9, "spell_slots_used": {"1": 3}})
    game.play()
    prompt = game.prompt()
    first, second = [json.loads(line) for line in prompt.splitlines() if line.startswith("{")]
    assert (first["name"], first["hp"], first["spell_slots"]["1"]) == ("Örjan", "9/27", "1/4")
    assert (first["attack"], first["spell_attack"]) == ({"STR": 1, "DEX": 4}, 6)
    assert "Bardic Inspiration" in first["features"]
    assert (second["name"], second["attitude"]) == ("Mira", "Loyal")
    assert "spell_slots" not in second
    assert "red hair" not in prompt
    assert "hp_changes" in system_prompt(game)


def test_campaigns_without_characters_get_no_party_rules(game):
    game.play()
    assert "Party" not in game.prompt()
    assert "hp_changes" not in system_prompt(game)


def test_only_campaigns_without_characters_see_checks_as_text(game, call):
    example = "Perception: 14 + 3 = 17"
    game.play()
    assert example in system_prompt(game)
    create(call, "Mira", "Fighter")
    game.play("turn-0002")
    assert example not in system_prompt(game)
    assert "always has a check and never a text" in system_prompt(game)


def test_pact_slots_are_used_for_lower_spells_but_not_for_arcanum(game, call):
    create(call, "Hex", "Warlock", level=11)
    slots = [{"character": "Hex", "level": level} for level in (1, 6)]
    game.answer("Zap.", spell_slots_used=slots)
    assert len(game.play().json()["messages"]) == 1
    (warlock,) = call("GET", "/state")["characters"]
    assert warlock["spell_slots"] == {"5": {"current": 2, "max": 3}}


def test_xp_goes_to_the_party_but_not_to_npcs(game, call):
    create(call, "Mira", "Fighter", role="companion")
    create(call, "Baron", "Rogue", role="npc")
    game.answer("Won.", xp_award=50)
    assert game.play().json()["messages"][-1]["text"] == "XP: Mira +50"
    assert [hero["xp"] for hero in call("GET", "/state")["characters"]] == [50, 0]


@pytest.mark.parametrize(("level", "limit"), [(1, 150), (4, 1900), (19, 25_000), (20, 25_000)])
def test_xp_limit(level, limit):
    assert rules.max_xp_award(level) == limit


@pytest.mark.parametrize(
    "changes",
    [
        {"hp_changes": [{"character": "Mira", "type": "damage", "amount": "lots"}]},
        {"hp_changes": [{"character": "Mira", "type": "damage", "amount": "999d6"}]},
        {"hp_changes": [{"character": "Mira", "type": "curse", "amount": 1}]},
        {"spell_slots_used": [{"character": "Mira", "level": 10}]},
        {"xp_award": -5},
    ],
)
def test_invalid_party_changes_are_rejected(changes):
    with pytest.raises(ValidationError):
        StateChanges.model_validate(changes)


def test_numbers_in_text_are_accepted():
    change = {"character": "Mira", "type": "damage", "amount": "5"}
    assert StateChanges.model_validate({"hp_changes": [change]}).hp_changes[0].amount == 5
