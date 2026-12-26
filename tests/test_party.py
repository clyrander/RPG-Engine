from __future__ import annotations

import json

import pytest

from app.schemas.llm import UNREADABLE_CHECK, LlmMessage
from app.services import party_service, turn_service
from app.services import rules_engine as rules
from app.services.llm_parser import parse_reply

ABILITIES = {"STR": 8, "DEX": 14, "CON": 13, "INT": 10, "WIS": 12, "CHA": 18}
BARD = {
    "name": "Örjan",
    "class_name": "Bard",
    "level": 4,
    "abilities": ABILITIES,
    "skill_proficiencies": ["Stealth"],
    "visual_prompt": "red hair",
    "trust_note": "Trusts nobody",
}


@pytest.fixture
def bard(call):
    return call("POST", "/characters", BARD, status=201)


@pytest.fixture
def highest(monkeypatch):
    """Every die shows its highest number."""
    monkeypatch.setattr(rules.secrets, "randbelow", lambda sides: sides - 1)


@pytest.fixture
def hero(call):
    return lambda: call("GET", "/state")["characters"][0]


def check(**changes) -> dict:
    values = {"character": "örjan", "type": "skill", "skill": "stealth", "dc": 15} | changes
    return {"type": "dice_check", "check": values}


def texts(turn) -> list[str]:
    return [message["text"] for message in turn["messages"]]


# --- Checks ------------------------------------------------------------------


def test_checks_are_calculated_from_the_sheet(game, bard, monkeypatch):
    pool = [12, 5, 17, 20, 9, 3, 10, 2, 2, 2]
    monkeypatch.setattr(turn_service, "_roll_dice", lambda: pool)
    messages = [
        check() | {"text": "Stealth 99, success"},
        check(type="save", ability="Strength", dc=17, mode="advantage"),
        check(type="attack", dc=30),
        {"type": "dice_check", "text": "Goblin: 9 vs DC 5"},
        check(type="ability", ability="int", dc=10, success=True),
        check(type="spell_attack", dc=16, success=True),
        check(character="Goblin", dc=8),
    ]
    game.provider.reply = game.completion(json.dumps({"messages": messages}))
    assert texts(game.play().json()) == [
        "Örjan, Stealth: 12 + 4 = 16 vs DC 15, success",
        "Örjan, Strength save with advantage (5, 17): 17 - 1 = 16 vs DC 17, failure",
        "Örjan, attack: 20 + 4 = 24 vs AC 30, critical hit",
        "Goblin: 9 vs DC 5",
        "Örjan, Intelligence: 3 + 0 = 3 vs DC 10, failure (told as a success)",
        "Örjan, spell attack: 10 + 6 = 16 vs AC 16, hit",
        "Goblin, Stealth vs 8",
    ]


def test_party_checks_written_as_text_are_logged(game, bard, caplog):
    messages = [
        check(),
        {"type": "dice_check", "text": "ÖRJAN — Stealth: 14 + 4 = 18 vs DC 15, success"},
        {"type": "dice_check", "speaker": "Örjan", "text": "Stealth: 9 vs DC 15"},
        # Not checks by the party.
        {"type": "dice_check", "text": "Goblin, attack on Örjan: 9 vs AC 12, miss"},
        {"type": "dice_check", "text": "Örjan's rival, Stealth: 9 vs DC 12"},
        {"type": "dice_check", "text": "Örjans rival, Stealth: 9 vs DC 12"},
        check(character="Goblin"),
        {"text": "Örjan hides."},
    ]
    game.provider.reply = game.completion(json.dumps({"messages": messages}))
    shown = texts(game.play().json())
    assert messages[1]["text"] in shown
    (line,) = [m for m in caplog.messages if m.startswith("unstructured_check")]
    assert line == (
        f"unstructured_check in {game.slug}: 2 of 3 party checks by the model some/model"
    )
    assert len(game.provider.requests) == 1

    caplog.clear()
    game.provider.reply = game.completion(json.dumps({"messages": [check(), messages[3]]}))
    game.play("turn-0002")
    assert "unstructured_check" not in caplog.text


def test_without_a_party_no_check_is_unstructured():
    message = LlmMessage.model_validate({"type": "dice_check", "text": "Stealth: 9"})
    assert party_service.count_checks([message], []) == (0, 0)


def test_more_checks_than_dice_are_rolled_by_the_app(highest):
    message = LlmMessage.model_validate(check(character="Goblin") | {"text": "Hm"})
    assert party_service.resolve_checks([message], [], []) == [message]


@pytest.mark.parametrize(
    "changes",
    [{"skill": "Juggling"}, {"skill": None}, {"type": "save"}, {"dc": "hard"}, {"type": "luck"}],
)
def test_bad_checks_fall_back_to_the_text(changes):
    message = check(**changes) | {"text": "Stealth, success"}
    reply = parse_reply(json.dumps({"messages": [message]}))
    assert (reply.status, reply.messages[0].check) == ("ok", None)
    assert reply.messages[0].text == "Stealth, success"


def test_unreadable_checks_still_use_their_roll(game, bard, monkeypatch):
    monkeypatch.setattr(turn_service, "_roll_dice", lambda: [1, 12] + [2] * 8)
    messages = [check(skill="Juggling"), check()]
    game.provider.reply = game.completion(json.dumps({"messages": messages}))
    assert texts(game.play().json()) == [
        UNREADABLE_CHECK,
        "Örjan, Stealth: 12 + 4 = 16 vs DC 15, success",
    ]


# --- State changes -----------------------------------------------------------


def test_damage_healing_slots_and_xp_are_applied_once(game, call, bard, hero, highest):
    call("PATCH", f"/characters/{bard['id']}", {"temp_hp": 5})
    game.answer(
        "Ouch.",
        hp_changes=[
            {"character": "ÖRJAN", "type": "damage", "amount": "2d6+1"},
            {"character": "Örjan", "type": "healing", "amount": 3},
            {"character": "Goblin", "type": "damage", "amount": 7},
        ],
        spell_slots_used=[{"character": "Örjan", "level": level} for level in (0, 1, 3)],
        xp_award=1_000_000,
    )
    turn = game.play().json()
    assert texts(turn) == [
        "Ouch.",
        "Örjan takes 13 damage (2d6+1: 6, 6): 19/27 HP",
        "Örjan regains 3 HP: 22/27 HP",
        "Örjan has no level 3 spell slot left",
        "XP: Örjan +1900",
    ]
    assert game.play().json() == turn
    after = hero()
    assert (after["hp_current"], after["temp_hp"], after["xp"]) == (22, 0, 4600)
    assert after["spell_slots"]["1"] == {"current": 3, "max": 4}


@pytest.mark.parametrize(
    ("kind", "amount", "expected"),
    [
        ("damage", 3, (20, 1)),
        ("damage", -6, (18, 0)),
        ("damage", 500, (0, 0)),
        ("healing", 500, (27, 4)),
        ("temp_hp", 3, (20, 4)),
        ("temp_hp", 9, (20, 9)),
    ],
)
def test_hit_points_stay_within_limits(game, call, bard, hero, kind, amount, expected):
    call("PATCH", f"/characters/{bard['id']}", {"hp_current": 20, "temp_hp": 4})
    game.answer("Hm.", hp_changes=[{"character": "Örjan", "type": kind, "amount": amount}])
    game.play()
    after = hero()
    assert (after["hp_current"], after["temp_hp"]) == expected


def test_changes_use_the_sheet_as_it_is_when_the_answer_arrives(game, call, bard, hero):
    game.answer("Ouch.", hp_changes=[{"character": "Örjan", "type": "damage", "amount": 4}])
    reply = game.provider.reply

    def handle(_request):
        call("PATCH", f"/characters/{bard['id']}", {"hp_current": 10})
        return reply

    game.provider.handle = handle
    game.play()
    assert hero()["hp_current"] == 6
