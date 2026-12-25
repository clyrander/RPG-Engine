from __future__ import annotations

import httpx
import pytest

from app.services import rules_engine as rules

ABILITIES = {"STR": 8, "DEX": 14, "CON": 14, "INT": 16, "WIS": 12, "CHA": 18}


@pytest.fixture
def wizard(call):
    body = {"name": "Mira", "class_name": "Wizard", "level": 5, "abilities": ABILITIES}
    hero = call("POST", "/characters", body, status=201)
    edits = {"hp_current": 5, "spell_slots_used": {"1": 2, "3": 1}}
    return call("PATCH", f"/characters/{hero['id']}", edits)


@pytest.fixture
def rest(call):
    def send(kind="short_rest", turn_id="turn-0001", *, status=200, **options):
        body = {"client_turn_id": turn_id, "kind": kind, **options}
        return call("POST", "/rest", body, status=status)

    return send


@pytest.fixture
def hero(call):
    return lambda: call("GET", "/state")["characters"][0]


def texts(turn):
    return [message["text"] for message in turn["messages"]]


def test_quiet_rest_needs_no_llm(game, call, wizard, rest, hero, monkeypatch):
    game.client.patch("/api/settings", json={"llm_model": ""})
    monkeypatch.setattr(rules.secrets, "randbelow", lambda sides: 2)
    turn = rest(hit_dice={wizard["id"]: 2}, recover=True)
    assert (turn["kind"], turn["status"], turn["parse_status"]) == ("short_rest", "complete", None)
    assert texts(turn) == ["Mira takes a Short Rest: 15/32 HP, 2d6 Hit Dice spent (3, 3)"]
    after = hero()
    assert (after["hp_current"], after["hit_dice_remaining"]) == (15, 3)
    assert after["spell_slots_used"] == {"1": 2}
    # Resending it rests no more, and undoing it brings everything back.
    assert rest(hit_dice={wizard["id"]: 2}) == turn
    assert hero() == after
    call("POST", "/turns/turn-0001/undo", {}, status=204)
    assert hero() == wizard
    assert game.provider.requests == []


def test_played_rest_tells_the_dungeon_master(game, call, wizard, rest, hero):
    game.answer("Owls hoot.", hours_passed=30, travel={"direction": "N"})
    before = call("GET", "/world")["map"]
    turn = rest("long_rest", narrate=True, text="Vi slår läger")
    assert turn["player_text"] == "Vi slår läger"
    assert texts(turn) == [
        "Mira takes a Long Rest: 32/32 HP, everything restored",
        "Owls hoot.",
    ]
    assert "THE PARTY RESTS THIS TURN" in game.prompt()
    assert '"hp":"32/32"' in game.prompt()
    assert hero()["spell_slots_used"] == {}
    after = call("GET", "/world")["map"]
    # From 8 in the morning to 4 in the afternoon, whatever the Dungeon Master said.
    assert before["time"] != after["time"]
    assert after["position"] == before["position"]
    game.play("turn-0002")
    assert "THE PARTY RESTS THIS TURN" not in game.prompt()


def test_failed_and_regenerated_rests_keep_their_rolls(game, call, wizard, rest, hero):
    game.provider.reply = httpx.Response(400)
    rest(hit_dice={wizard["id"]: 3}, narrate=True, status=502)
    assert hero() == wizard
    game.answer("Quiet.")
    turn = game.play(text="We take a short rest.").json()
    assert turn["kind"] == "short_rest"
    again = call("POST", "/turns/turn-0001/regenerate", {"client_turn_id": "turn-0002"})
    assert again["kind"] == "short_rest"
    assert texts(again) == texts(turn)


def test_when_the_party_cannot_rest(game, call, rest):
    assert "nobody" in rest(status=409)["error"]["message"]
    body = {"name": "Mira", "class_name": "Wizard", "abilities": ABILITIES}
    mira = call("POST", "/characters", body, status=201)
    call("PATCH", f"/characters/{mira['id']}", {"hp_current": 0})
    assert "dying" in rest(status=409)["error"]["message"]
    call("PATCH", f"/characters/{mira['id']}", {"hp_current": 1})
    game.answer("Goblins!", in_combat=True)
    game.play()
    assert "fight" in rest(turn_id="turn-0002", status=409)["error"]["message"]
    assert len(game.turns()) == 1


@pytest.mark.parametrize(
    "options", [{"kind": "nap"}, {"hit_dice": {"1": -1}}, {"hit_dice": {"1": 21}}, {"x": 1}]
)
def test_invalid_rests_are_rejected(wizard, rest, options):
    rest(**{"kind": "short_rest", **options}, status=422)
