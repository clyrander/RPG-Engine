from __future__ import annotations

import json

import pytest

from app.config import PROJECT_ROOT
from app.db.campaign_db import campaign_db_path
from app.db.connection import open_db
from app.services import rules_engine as rules
from app.services import turn_service

ABILITIES = {"STR": 8, "DEX": 14, "CON": 14, "INT": 16, "WIS": 12, "CHA": 18}


@pytest.fixture
def mira(call, monkeypatch):
    monkeypatch.setattr(turn_service, "_roll_dice", lambda: [12, 5, 17] + [9] * 7)
    monkeypatch.setattr(rules.secrets, "randbelow", lambda sides: 2)
    body = {"name": "Mira", "class_name": "Bard", "level": 4, "abilities": ABILITIES}
    hero = call("POST", "/characters", body, status=201)
    return call("PATCH", f"/characters/{hero['id']}", {"hp_current": 20})


def dice(turn):
    return [message["dice"] for message in turn["messages"]]


def test_messages_carry_the_dice_behind_them(game, mira):
    check = {"character": "Mira", "type": "skill", "skill": "Stealth", "dc": 10}
    messages = [
        # Dice in the reply are ignored: only the app rolls.
        {"text": "Shh.", "dice": [{"sides": 20, "rolls": [20]}]},
        {"type": "dice_check", "check": check},
        {"type": "dice_check", "check": check | {"mode": "advantage"}},
        {"type": "dice_check", "text": "Goblin: 9 vs DC 5"},
    ]
    hits = [{"character": "Mira", "type": "damage", "amount": amount} for amount in ("2d6+1", 3)]
    reply = {"messages": messages, "state_changes": {"hp_changes": hits}}
    game.provider.reply = game.completion(json.dumps(reply))
    turn = game.play().json()
    d20 = [[{"sides": 20, "rolls": rolls}] for rolls in ([12], [5, 17])]
    assert dice(turn) == [[], *d20, [], [{"sides": 6, "rolls": [3, 3]}], []]
    assert game.turns() == [turn]


def test_death_saves_and_rests_carry_their_dice(game, call, mira):
    body = {"client_turn_id": "turn-0001", "kind": "short_rest", "hit_dice": {mira["id"]: 2}}
    assert dice(call("POST", "/rest", body)) == [[{"sides": 8, "rolls": [3, 3]}]]
    call("PATCH", f"/characters/{mira['id']}", {"hp_current": 0})
    assert dice(game.play("turn-0002").json()) == [[{"sides": 20, "rolls": [9]}], []]


@pytest.mark.parametrize("value", ["nonsense", "{}", '[{"sides": 1, "rolls": [1]}]'])
def test_unreadable_dice_are_left_out(game, settings, value):
    game.play()
    with open_db(campaign_db_path(settings, game.slug)) as db:
        db.execute("UPDATE messages SET dice = ?", (value,))
    assert dice(game.turns()[0]) == [[]]


def test_the_dice_library_has_its_licences():
    folder = PROJECT_ROOT / "static" / "vendor" / "dice-box-threejs"
    for name in ("LICENSE", "LICENSE-three", "LICENSE-cannon-es"):
        assert "Permission is hereby granted" in (folder / name).read_text(encoding="utf-8")
