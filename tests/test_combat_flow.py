"""How a fight moves on and ends, and what the player is told about unclear changes."""

from __future__ import annotations

import json

from app.schemas.combat import MAX_ENEMIES
from tests.test_combat import (  # noqa: F401 - some are fixtures
    GOBLINS,
    OVER,
    create,
    hit,
    order,
    rolls,
    turn,
)


def test_the_prompt_tells_which_turns_to_play(game, create, turn, order):  # noqa: F811
    rule = "The defeated are out of the fight"
    create()
    create("Bo")
    turn(enemies=[GOBLINS])
    assert "Fight, round" not in game.prompt() and rule not in game.prompt()
    turn()
    assert "- 10 Mira (pc), acts now\n" in game.prompt() and rule in game.prompt()
    assert "in this order: Mira. Then stop, before the next turn of Bo." in game.prompt()
    assert order() == (1, ["Mira up", "*Bo up", "Goblin 1 up", "Goblin 2 up"])
    turn()
    assert "in this order: Bo, Goblin 1, Goblin 2. Then stop" in game.prompt()
    assert order() == (2, ["*Mira up", "Bo up", "Goblin 1 up", "Goblin 2 up"])


def test_the_defeated_are_skipped(game, create, turn, order):  # noqa: F811
    create()
    turn(enemies=[GOBLINS])
    turn(hp_changes=[hit("Goblin 1", 7)])
    turn()
    assert "in this order: Mira, Goblin 2. Then stop, before the next turn of Mira" in game.prompt()
    assert order() == (3, ["*Mira up", "Goblin 1 defeated", "Goblin 2 up"])


def test_a_party_that_is_down_still_gets_a_round(game, call, create, turn, order):  # noqa: F811
    mira = create()
    turn(enemies=[GOBLINS])
    call("PATCH", f"/characters/{mira['id']}", {"hp_current": 0, "death_save_successes": 3})
    assert order() == (1, ["Mira stable", "*Goblin 1 up", "Goblin 2 up"])
    turn()
    assert "in this order: Goblin 1, Goblin 2. Then stop" in game.prompt()
    assert order() == (2, ["Mira stable", "*Goblin 1 up", "Goblin 2 up"])


def test_only_readable_turns_in_character_move_on(game, create, turn, order):  # noqa: F811
    create()
    turn(enemies=[GOBLINS])
    before = order()
    game.answer("Ten feet.")
    body = {"client_turn_id": "turn-ooc1", "text": "How far?", "ooc": True}
    assert game.client.post(game.url, json=body).status_code == 200
    assert order() == before
    game.provider.reply = game.completion("Just prose")
    assert game.play("turn-raw1").json()["parse_status"] == "raw_text"
    assert order() == before


def test_the_fight_ends_when_no_enemy_is_left(call, create, turn, order):  # noqa: F811
    create()
    turn(enemies=[GOBLINS])
    notes = turn(hp_changes=[hit("Goblin 1", 7)], enemies_left=["Goblin"])
    assert notes[1:] == ["Goblin 2 is out of the fight", OVER]
    assert (order(), call("GET", "/state")["in_combat"]) == (None, False)
    # The next fight starts from the beginning.
    turn(enemies=[GOBLINS])
    assert order() == (1, ["*Mira up", "Goblin 1 up", "Goblin 2 up"])


def test_reinforcements_keep_the_fight_going(create, turn, order):  # noqa: F811
    create()
    turn(enemies=[{"name": "Goblin", "hp": 7}])
    turn(hp_changes=[hit("Goblin", 7)], enemies=[{"name": "Ogre", "hp": 59, "initiative": -1}])
    assert order() == (2, ["*Mira up", "Goblin defeated", "Ogre up"])


def test_the_dungeon_master_can_end_the_fight(create, turn, order):  # noqa: F811
    create()
    turn(enemies=[GOBLINS])
    turn(in_combat=False)
    assert order() is None


def test_repeated_and_unclear_enemies_are_told(create, turn, order):  # noqa: F811
    create()
    turn(enemies=[GOBLINS])
    before = order()[1]
    assert turn(in_combat=True, enemies=[GOBLINS]) == ["Goblin is already in the fight"]
    assert turn(hp_changes=[hit("Goblin", 5), hit("Dragon", 5)]) == [
        "It is unclear which Goblin was meant, so nothing was changed",
        "Nobody called Dragon is in the fight, so nothing was changed",
    ]
    assert order()[1] == before


def test_there_is_a_limit_to_the_enemies(create, turn, order):  # noqa: F811
    create()
    notes = turn(enemies=[GOBLINS | {"count": 15}, {"name": "Wolf", "count": 15, "hp": 5}])
    assert notes[1:] == [f"A fight has at most {MAX_ENEMIES} enemies, so some were left out"]
    assert len(order()[1]) == MAX_ENEMIES + 1


def test_an_npc_with_a_sheet_can_be_an_enemy(create, turn, order):  # noqa: F811
    create()
    baron = create("Baron", "npc")
    turn(enemies=[{"name": "Baron", "hp": 1, "initiative": 9}])
    assert order()[1] == ["*Mira up", "Baron up"]
    assert turn(hp_changes=[hit("Baron", baron["hp_max"])])[-1] == OVER


def test_invalid_enemies_are_corrected(game, create, order):  # noqa: F811
    create()
    bad = {"messages": [{"text": "Goblins!"}], "state_changes": {"enemies": [{"name": "Goblin"}]}}
    good = {"state_changes": {"enemies": [GOBLINS]}}
    game.provider.replies = [game.completion(json.dumps(item)) for item in (bad, good)]
    assert game.play().json()["parse_status"] == "repaired"
    request = json.loads(game.provider.requests[1].content)["messages"][3]["content"]
    assert "state_changes.enemies.0.hp: Field required" in request
    assert len(order()[1]) == 3
