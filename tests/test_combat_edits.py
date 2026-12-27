"""Fights and the player's own edits, undo, older campaigns and imports."""

from __future__ import annotations

import json

import httpx
import pytest

from app.db.campaign_db import campaign_db_path
from app.db.connection import open_db
from tests.test_combat import (  # noqa: F401 - some are fixtures
    GOBLINS,
    create,
    hit,
    order,
    rolls,
    turn,
)


@pytest.fixture
def db(game, settings):
    with open_db(campaign_db_path(settings, game.slug)) as conn:
        yield conn


def forget_combat(db):
    """Make the snapshots look like those from before migration v16."""
    for column in ("state_before", "state_after"):
        state = json.loads(db.execute(f"SELECT {column} FROM turns").fetchone()[0])
        del state["combat"]
        db.execute(f"UPDATE turns SET {column} = ?", (json.dumps(state),))


def test_the_player_can_move_the_turn_and_end_the_fight(call, create, turn, order):  # noqa: F811
    create()
    call("POST", "/combat/next", status=409)
    call("POST", "/combat/end", status=409)
    turn(enemies=[GOBLINS])
    assert call("POST", "/combat/next")["combatants"][1]["is_active"] is True
    call("POST", "/combat/next")
    call("POST", "/combat/next")
    assert order() == (2, ["*Mira up", "Goblin 1 up", "Goblin 2 up"])
    call("POST", "/combat/end", status=204)
    assert order() is None


def test_the_player_can_correct_hit_points(call, create, turn, order):  # noqa: F811
    create()
    turn(enemies=[GOBLINS])
    call("POST", "/combat/enemies/2/hp", {"delta": -99})
    assert order()[1][1] == "Goblin 1 defeated"
    call("POST", "/combat/enemies/2/hp", {"delta": 3})
    assert order()[1][1] == "Goblin 1 bloodied"
    # Mira has a sheet for that.
    call("POST", "/combat/enemies/1/hp", {"delta": 3}, status=404)
    call("POST", "/combat/enemies/2/hp", {"delta": 3, "hp": 1}, status=422)


@pytest.mark.parametrize(
    ("path", "status", "expected"),
    [
        ("/combat/next", 200, (1, ["Mira up", "*Goblin 1 up", "Goblin 2 up"])),
        ("/combat/end", 204, None),
    ],
)
def test_a_click_during_the_answer_stands(
    game, call, create, turn, order, path, status, expected  # noqa: F811
):
    create()
    turn(enemies=[GOBLINS])

    def handle(_request):
        call("POST", path, status=status)
        return game.completion(json.dumps({"messages": [{"text": "Hm."}]}))

    game.provider.handle = handle
    assert game.play("turn-click").status_code == 200
    assert order() == expected


def test_undo_restores_the_whole_fight(call, create, turn):  # noqa: F811
    create()
    turn(enemies=[GOBLINS])
    before = call("GET", "/state")
    turn(hp_changes=[hit("Goblin 1", 4)])
    call("POST", "/turns/turn-0002/undo", {}, status=204)
    assert call("GET", "/state") == before
    call("POST", "/turns/turn-0001/undo", {}, status=204)
    state = call("GET", "/state")
    assert (state["combat"], state["in_combat"]) == (None, False)


def test_undo_after_ending_the_fight_brings_it_back(call, create, turn, order):  # noqa: F811
    create()
    turn(enemies=[GOBLINS])
    before = order()
    turn(hp_changes=[hit("Goblin 1", 4)])
    call("POST", "/combat/end", status=204)
    assert "combat" in call("GET", "/state")["undo"]["warning"]
    call("POST", "/turns/turn-0002/undo", {}, status=409)
    call("POST", "/turns/turn-0002/undo", {"discard_edits": True}, status=204)
    assert (order(), call("GET", "/state")["in_combat"]) == (before, True)


def test_regenerate_plays_the_same_turns_again(call, create, turn, order):  # noqa: F811
    create()
    turn(enemies=[GOBLINS])
    turn(hp_changes=[hit("Goblin 1", 4)])
    after = order()
    call("POST", "/turns/turn-0002/regenerate", {"client_turn_id": "turn-0099"})
    assert order() == after


def test_a_failed_turn_leaves_the_fight_alone(game, create, turn, order):  # noqa: F811
    create()
    turn(enemies=[GOBLINS])
    before = order()
    game.provider.reply = httpx.Response(400)
    assert game.play("turn-fail").status_code == 502
    assert order() == before


def test_a_fight_from_before_v16_is_picked_up(game, db, create, turn, order):  # noqa: F811
    create()
    turn(in_combat=True)
    db.execute("DELETE FROM combat")
    forget_combat(db)
    assert order() == (1, [])
    turn(enemies=[GOBLINS])
    assert "No enemies are listed yet." in game.prompt()
    assert order() == (1, ["*Mira up", "Goblin 1 up", "Goblin 2 up"])


def test_snapshots_from_before_v16_can_be_undone(call, db, create, turn):  # noqa: F811
    create()
    turn(in_combat=True)
    forget_combat(db)
    call("POST", "/turns/turn-0001/undo", {"discard_edits": True}, status=204)
    assert call("GET", "/state")["in_combat"] is False


def test_a_deleted_character_leaves_the_fight(call, create, turn, order):  # noqa: F811
    mira = create()
    turn(enemies=[GOBLINS])
    call("DELETE", f"/characters/{mira['id']}", status=204)
    assert order() == (1, ["*Goblin 1 up", "Goblin 2 up"])
    # SQLite reuses the id, but someone new does not take over the old place.
    assert create("Bo")["id"] == mira["id"]
    assert len(order()[1]) == 2
    assert turn() == ["Initiative: Bo (10)"]
    assert len(order()[1]) == 3


def test_import_checks_the_fight(game, call, db, create, turn):  # noqa: F811
    create()
    turn(enemies=[GOBLINS])
    url = f"/api/campaigns/{game.slug}/export"
    copy = game.client.post("/api/campaigns/import", content=game.client.get(url).content)
    state = game.client.get(f"/api/campaigns/{copy.json()['slug']}/state").json()
    assert state["combat"] == call("GET", "/state")["combat"]
    data = json.loads(db.execute("SELECT data FROM combat").fetchone()[0])
    data["combatants"][1]["monster"]["hp_current"] = 999
    db.execute("UPDATE combat SET data = ?", (json.dumps(data),))
    bad = game.client.post("/api/campaigns/import", content=game.client.get(url).content)
    assert bad.status_code == 422
