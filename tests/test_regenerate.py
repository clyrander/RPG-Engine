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
def regenerate(call):
    """Replace a turn and return the new one, or the error if one is expected."""

    def send(old="turn-0001", new="turn-0002", *, status=200, **options):
        body = {"client_turn_id": new, **options}
        response = call("POST", f"/turns/{old}/regenerate", body, status=status)
        return response if status == 200 else response["error"]

    return send


def played(game):
    return [(turn["client_turn_id"], turn["status"]) for turn in game.turns()]


def dice(db):
    return db.execute("SELECT dice_pool FROM turns ORDER BY id DESC LIMIT 1").fetchone()[0]


def test_turn_is_replaced_with_the_same_text_and_dice(game, call, db, regenerate):
    game.play("turn-0000", text="I arrive")
    game.answer("A purse!", currency_delta={"gp": 5}, journal_entry="Found a purse")
    game.play(text="I search")
    rolls = dice(db)

    game.answer("A ring!", currency_delta={"gp": 2}, journal_entry="Found a ring")
    turn = regenerate()
    assert (turn["client_turn_id"], turn["player_text"]) == ("turn-0002", "I search")
    assert [message["text"] for message in turn["messages"]] == ["A ring!"]
    assert played(game) == [("turn-0000", "complete"), ("turn-0002", "complete")]
    assert dice(db) == rolls
    assert rolls.strip("[]") in game.prompt()
    # The Dungeon Master saw nothing of the old answer.
    assert "purse" not in game.prompt()
    assert "Coins: 0 gp" in game.prompt()

    state = call("GET", "/state")
    assert state["coins"]["label"] == "2g"
    assert state["undo"] == {"client_turn_id": "turn-0002", "warning": None}
    assert [entry["text"] for entry in call("GET", "/journal")["entries"]] == ["Found a ring"]


def test_resending_returns_the_same_turn(game, call, regenerate):
    game.play()
    game.answer("Paid.", currency_delta={"gp": 5})
    assert regenerate() == regenerate()
    assert len(game.provider.requests) == 2
    assert call("GET", "/state")["coins"]["label"] == "5g"


def test_double_click_while_the_answer_is_written(game, regenerate):
    game.play()
    errors, seen = [], []

    def handle(_request):
        errors.append(regenerate(status=409))
        errors.append(regenerate(new="turn-0003", status=409))
        seen.extend(played(game))
        return game.completion("Done")

    game.provider.handle = handle
    regenerate()
    assert [error["code"] for error in errors] == ["turn_in_progress"] * 2
    assert seen == [("turn-0002", "pending")]
    # A second click with an id of its own finds nothing left to replace.
    assert regenerate(new="turn-0003", status=404)["code"] == "not_found"
    assert played(game) == [("turn-0002", "complete")]


@pytest.mark.parametrize("through_play", [True, False])
def test_failed_answer_can_be_retried(game, call, db, regenerate, through_play):
    game.answer("Paid.", currency_delta={"gp": 5})
    game.play()
    rolls = dice(db)
    game.provider.reply = httpx.Response(400)
    assert regenerate(status=502)["code"] == "llm_error"
    assert played(game) == [("turn-0002", "failed")]
    assert game.turns()[0]["player_text"] == "I look around"
    assert call("GET", "/state")["coins"]["total_cp"] == 0

    game.answer("Paid.", currency_delta={"gp": 3})
    turn = game.play("turn-0002").json() if through_play else regenerate()
    assert (turn["status"], turn["player_text"]) == ("complete", "I look around")
    assert played(game) == [("turn-0002", "complete")]
    assert dice(db) == rolls
    assert call("GET", "/state")["coins"]["label"] == "3g"


def test_interrupted_answer_can_be_retried(game, db, regenerate):
    game.play("turn-0002")
    # What a crash after the old turn was replaced leaves behind.
    db.execute("DELETE FROM messages")
    db.execute("UPDATE turns SET status = 'pending', state_before = NULL, state_after = NULL")
    assert regenerate()["status"] == "complete"
    assert played(game) == [("turn-0002", "complete")]


@pytest.mark.parametrize("change", [{"llm_model": ""}, {"openrouter_api_key": None}])
def test_missing_settings_leave_the_old_turn(game, call, regenerate, change):
    game.answer("Paid.", currency_delta={"gp": 5}, journal_entry="Paid")
    game.play()
    before = game.turns(), call("GET", "/state"), call("GET", "/journal")
    game.client.patch("/api/settings", json=change)
    assert "Settings" in regenerate(status=409)["message"]
    assert (game.turns(), call("GET", "/state"), call("GET", "/journal")) == before
    assert len(game.provider.requests) == 1


def test_losing_edits_needs_consent(game, call, regenerate):
    game.answer("Paid.", currency_delta={"gp": 5})
    game.play()
    call("POST", "/coins", {"gp": 1})
    before = game.turns(), call("GET", "/state")
    assert regenerate(status=409)["code"] == "edits_would_be_lost"
    assert (game.turns(), call("GET", "/state")) == before
    assert len(game.provider.requests) == 1

    regenerate(discard_edits=True)
    assert call("GET", "/state")["coins"]["label"] == "5g"


def test_only_the_latest_turn_can_be_regenerated(game, regenerate):
    game.play()
    game.play("turn-0002")
    before = game.turns()
    assert "latest" in regenerate(new="turn-0003", status=409)["message"]
    assert game.turns() == before


@pytest.mark.parametrize("new", ["turn-0001", "turn-0002"])
def test_new_id_must_not_be_in_use(game, regenerate, new):
    game.play()
    game.play("turn-0002")
    before = game.turns()
    assert "in use" in regenerate("turn-0002", new, status=409)["message"]
    assert game.turns() == before


@pytest.mark.parametrize("options", [{"new": "short"}, {"text": "Something else"}])
def test_invalid_requests_are_rejected(game, regenerate, options):
    game.play()
    before = game.turns()
    regenerate(status=422, **options)
    assert game.turns() == before
