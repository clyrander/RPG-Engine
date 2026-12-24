from __future__ import annotations

import pytest

from app.db.campaign_db import campaign_db_path, migrate_campaign
from app.db.connection import open_db, transaction
from app.db.migrations import CAMPAIGN_MIGRATIONS, migrate, schema_version
from app.errors import EditsWouldBeLost
from app.services import state_service

BARD = {
    "name": "Örjan",
    "class_name": "Bard",
    "abilities": {"STR": 8, "DEX": 14, "CON": 13, "INT": 10, "WIS": 12, "CHA": 18},
}


@pytest.fixture
def db(game, settings):
    with open_db(campaign_db_path(settings, game.slug)) as conn:
        yield conn


@pytest.fixture
def play(game):
    """Play a turn with these changes and return its id."""

    def send(turn_id="turn-0001", **changes) -> int:
        game.answer("Fog.", **changes)
        return game.play(turn_id).json()["id"]

    return send


def roll_back(db, turn_id, **options):
    with transaction(db):
        state_service.roll_back(db, turn_id, **options)


def test_parts_the_turn_did_not_change_are_kept(call, db, play):
    turn_id = play(currency_delta={"gp": 5}, journal_entry="Found a purse", ambience="tavern")
    call("POST", "/items", {"name": "Rope"}, status=201)
    call("POST", "/characters", BARD, status=201)
    call("POST", "/journal", {"text": "Mine"}, status=201)
    edited = call("GET", "/state")

    roll_back(db, turn_id)
    state = call("GET", "/state")
    assert (state["coins"]["total_cp"], state["ambience"]) == (0, None)
    assert (state["items"], state["characters"]) == (edited["items"], edited["characters"])
    assert [entry["text"] for entry in call("GET", "/journal")["entries"]] == ["Mine"]


def test_lost_edits_are_named_and_need_consent(call, db, play):
    turn_id = play(currency_delta={"gp": 5}, add_items=["Rope"], in_combat=True)
    call("POST", "/coins", {"gp": 1})
    call("POST", "/items", {"name": "Torch"}, status=201)
    edited = call("GET", "/state")

    assert state_service.plan_rollback(db, turn_id).edited == ("total_cp", "items")
    with pytest.raises(EditsWouldBeLost, match="coins and items"):
        roll_back(db, turn_id)
    assert call("GET", "/state") == edited

    roll_back(db, turn_id, discard_edits=True)
    state = call("GET", "/state")
    assert (state["coins"]["total_cp"], state["items"]) == (0, [])
    assert state_service.read_state(db).in_combat is False


def test_sheets_are_rolled_back(call, db, play):
    before = call("POST", "/characters", BARD, status=201)
    turn_id = play(
        hp_changes=[{"character": "Örjan", "type": "damage", "amount": 4}],
        spell_slots_used=[{"character": "Örjan", "level": 1}],
        xp_award=50,
    )
    (after,) = call("GET", "/state")["characters"]
    assert (after["xp"], after["hp_current"]) == (50, before["hp_current"] - 4)
    roll_back(db, turn_id)
    assert call("GET", "/state")["characters"] == [before]


def test_edits_between_two_turns_are_found_when_undoing_both(call, db, play):
    first = play(currency_delta={"gp": 1})
    call("POST", "/coins", {"gp": 2})
    second = play("turn-0002", currency_delta={"gp": 4})

    roll_back(db, second)
    db.execute("DELETE FROM turns WHERE id = ?", (second,))
    assert call("GET", "/state")["coins"]["label"] == "3g"
    with pytest.raises(EditsWouldBeLost, match="coins"):
        roll_back(db, first)
    roll_back(db, first, discard_edits=True)
    assert call("GET", "/state")["coins"]["total_cp"] == 0


def test_turns_without_an_outcome_always_need_consent(call, db, play):
    turn_id = play(currency_delta={"gp": 5}, journal_entry="Found a purse")
    call("POST", "/items", {"name": "Rope"}, status=201)
    call("POST", "/journal", {"text": "Mine"}, status=201)
    db.execute("UPDATE turns SET state_after = NULL")

    assert state_service.plan_rollback(db, turn_id).edited is None
    with pytest.raises(EditsWouldBeLost, match="older version"):
        roll_back(db, turn_id)
    roll_back(db, turn_id, discard_edits=True)
    state = call("GET", "/state")
    assert (state["coins"]["total_cp"], state["items"]) == (0, [])
    assert [entry["text"] for entry in call("GET", "/journal")["entries"]] == ["Mine"]


def test_v3_campaign_is_upgraded_with_its_turns(tmp_path):
    path = tmp_path / "campaign.db"
    migrate(path, CAMPAIGN_MIGRATIONS[:3], create=True)
    with open_db(path) as conn:
        conn.execute(
            """
            INSERT INTO turns (client_turn_id, status, player_text, state_before, created_at)
            VALUES ('turn-0001', 'complete', 'hi', '{}', '')
            """
        )
    migrate_campaign(path)
    with open_db(path) as conn:
        assert schema_version(conn) == len(CAMPAIGN_MIGRATIONS)
        turn = conn.execute("SELECT player_text, state_before, state_after FROM turns").fetchone()
        assert tuple(turn) == ("hi", "{}", None)
