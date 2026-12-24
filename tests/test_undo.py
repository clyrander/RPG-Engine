from __future__ import annotations

import httpx
import pytest

from app.db.campaign_db import campaign_db_path
from app.db.connection import open_db


@pytest.fixture
def db(game, settings):
    with open_db(campaign_db_path(settings, game.slug)) as conn:
        yield conn


@pytest.fixture
def undo(call):
    """Undo a turn, returning the error if one is expected."""

    def send(turn_id="turn-0001", *, status=204, **body):
        response = call("POST", f"/turns/{turn_id}/undo", body, status=status)
        return response and response["error"]

    return send


def played(game):
    return [turn["client_turn_id"] for turn in game.turns()]


def test_undo_removes_the_turn_and_its_changes(game, call, db, undo):
    game.answer("A bell tolls.", currency_delta={"gp": 1}, journal_entry="Arrived")
    game.play()
    before, journal = call("GET", "/state"), call("GET", "/journal")
    game.answer("A purse!", currency_delta={"gp": 5}, journal_entry="Found a purse")
    game.play("turn-0002", text="I search")
    assert call("GET", "/state")["undo"] == {"client_turn_id": "turn-0002", "warning": None}

    undo("turn-0002")
    assert played(game) == ["turn-0001"]
    assert (call("GET", "/state"), call("GET", "/journal")) == (before, journal)
    assert db.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 1

    game.play("turn-0003", text="I wait")
    assert "A bell tolls." in game.prompt()
    assert "I search" not in game.prompt()
    assert "purse" not in game.prompt()


def test_turns_can_be_undone_one_after_another(game, call, undo):
    game.play()
    game.play("turn-0002")
    assert "latest" in undo("turn-0001", status=409)["message"]
    undo("turn-0002")
    undo("turn-0001")
    assert played(game) == []
    assert call("GET", "/state")["undo"] is None


def test_losing_edits_needs_consent(game, call, undo):
    game.answer("Paid.", currency_delta={"gp": 5})
    game.play()
    call("POST", "/coins", {"gp": 1})
    state = call("GET", "/state")
    assert "coins" in state["undo"]["warning"]

    error = undo(status=409)
    assert error == {"code": "edits_would_be_lost", "message": state["undo"]["warning"]}
    assert (played(game), call("GET", "/state")) == (["turn-0001"], state)

    undo(discard_edits=True)
    assert played(game) == []
    assert call("GET", "/state")["coins"]["total_cp"] == 0


def test_turn_without_an_outcome_is_offered_with_a_warning(game, call, db):
    game.play()
    db.execute("UPDATE turns SET state_after = NULL")
    assert "older version" in call("GET", "/state")["undo"]["warning"]


@pytest.mark.parametrize("snapshot", [None, "nonsense"])
def test_turn_without_a_usable_snapshot_is_not_offered(game, call, db, undo, snapshot):
    game.play()
    db.execute("UPDATE turns SET state_before = ?", (snapshot,))
    assert call("GET", "/state")["undo"] is None
    assert undo(status=409, discard_edits=True)["code"] == "conflict"
    assert played(game) == ["turn-0001"]


def test_repeated_undo_never_removes_a_newer_turn(game, undo):
    first = game.play().json()
    undo()
    second = game.play("turn-0002").json()
    # SQLite gives the new turn the id of the deleted one.
    assert second["id"] == first["id"]
    assert undo(status=404)["code"] == "not_found"
    assert played(game) == ["turn-0002"]


def test_failed_turn_does_not_block_undo(game, call, undo):
    game.play()
    game.provider.reply = httpx.Response(400)
    assert game.play("turn-0002").status_code == 502
    assert call("GET", "/state")["undo"]["client_turn_id"] == "turn-0001"
    undo("turn-0002", status=409)
    undo("turn-0001")
    assert played(game) == ["turn-0002"]


def test_undo_waits_for_the_turn_being_played(game, undo):
    game.play()
    errors = []

    def handle(_request):
        errors.append(undo(status=409))
        return game.completion("Done")

    game.provider.handle = handle
    assert game.play("turn-0002").status_code == 200
    assert [error["code"] for error in errors] == ["turn_in_progress"]
    assert played(game) == ["turn-0001", "turn-0002"]


def test_unknown_fields_are_rejected(game, undo):
    game.play()
    undo(status=422, discard=True)
    assert played(game) == ["turn-0001"]
