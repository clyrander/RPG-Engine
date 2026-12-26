"""Correcting state changes, when a correction is skipped, and what is kept of it."""

from __future__ import annotations

import json

import httpx
import pytest

from app.db.campaign_db import campaign_db_path
from app.db.connection import open_db
from app.services import context_budget, memory_service, prompt_service, turn_service
from app.services import rules_engine as rules
from tests.test_correction import (  # noqa: F401 - mira and play are fixtures
    INVALID,
    PAID,
    RIGHT,
    RIGHT_LINE,
    SECRET,
    WRONG,
    WRONG_LINE,
    check,
    earned,
    mira,
    play,
    reply,
    texts,
)


def test_invalid_changes_are_asked_for_alone(game, call, mira, play):
    first = reply("You find a purse.", changes=INVALID)
    turn, logged = play(first, {"state_changes": PAID | {"add_items": ["Rope"]}})
    assert logged == [("invalid_state", "corrected")]
    assert (texts(turn), turn["parse_status"]) == (["You find a purse."], "repaired")
    assert earned(call) == 500
    assert [item["name"] for item in call("GET", "/state")["items"]] == ["Rope"]
    request = json.loads(game.provider.requests[1].content)["messages"][3]["content"]
    assert "state_changes.add_items.0.quantity: Input should be greater" in request
    assert prompt_service.CORRECT_STATE in request
    assert prompt_service.WRONG_STORY not in request


@pytest.mark.parametrize("answer", [{"state_changes": INVALID}, {"state_changes": {}}, "Sorry"])
def test_changes_that_stay_invalid_are_still_rejected(call, mira, play, answer):
    turn, logged = play(reply("A purse.", changes=INVALID), answer)
    assert logged == [("invalid_state", "kept_invalid")]
    assert (turn["parse_status"], earned(call)) == ("state_rejected", 0)


def test_both_mistakes_are_corrected_with_one_request(call, mira, play):
    first = reply("You solve it.", check(), changes=INVALID)
    turn, logged = play(first, reply("You fail, but find a purse.", check(False), changes=PAID))
    assert logged == [("both", "corrected")]
    assert (texts(turn)[1], earned(call)) == (RIGHT_LINE, 500)


def test_it_is_on_by_default_and_can_be_turned_off(game, mira, play):
    assert game.client.get("/api/settings").json()["correct_replies"] is True
    saved = game.client.patch("/api/settings", json={"correct_replies": False}).json()
    assert saved["correct_replies"] is False
    turn, logged = play(WRONG)
    assert logged == [("story_mismatch", "disabled")]
    assert texts(turn)[1] == WRONG_LINE
    game.client.patch("/api/settings", json={"correct_replies": True})
    assert play(WRONG, RIGHT, turn_id="turn-0002")[1] == [("story_mismatch", "corrected")]


def test_a_reply_that_was_cut_off_is_not_corrected(mira, play):
    choice = {"message": {"content": json.dumps(WRONG)}, "finish_reason": "length"}
    turn, logged = play(httpx.Response(200, json={"choices": [choice]}))
    assert logged == [("story_mismatch", "skipped_cut_off")]
    assert turn["note"] == turn_service.CUT_OFF


def test_a_correction_must_fit_the_context(game, mira, play, monkeypatch):
    # The long reply would otherwise start a summary, which is a request too.
    monkeypatch.setattr(memory_service, "_summarize_once", lambda *_: False)
    play(RIGHT)
    sent = json.loads(game.provider.requests[0].content)["messages"]
    context = 16_384
    room = context_budget.room(context) - context_budget.prompt_size(sent)
    game.client.patch("/api/settings", json={"context_tokens": context})
    long = reply("x" * room, check())
    assert play(long, turn_id="turn-0002")[1] == [("story_mismatch", "skipped_context")]


def test_extra_rolls_are_the_same_for_the_correction(mira, play, monkeypatch):
    """The turn has ten rolls, so the eleventh check needs one more."""
    rolled = iter([2, 19])
    monkeypatch.setattr(rules.secrets, "randbelow", lambda sides: next(rolled))
    others = [check(dc=1) for _ in range(10)]
    first = reply("You solve it.", *others, check())
    turn, logged = play(first, reply("You fail.", *others, check(False)))
    assert logged == [("story_mismatch", "corrected")]
    assert texts(turn)[-1] == RIGHT_LINE


def test_a_corrected_turn_is_undone_as_one(call, mira, play):
    before = call("GET", "/state")
    play(WRONG, reply("You fail, but find a purse.", check(False), changes=PAID))
    assert earned(call) == 500
    call("POST", "/turns/turn-0001/undo", {}, status=204)
    assert call("GET", "/state") == before


def test_both_replies_are_kept_but_secrets_are_not_shown(game, settings, mira, play, caplog):
    secrets = {"dm_notebook": {"facts": [{"text": SECRET}]}}
    turn, _ = play(WRONG | secrets, RIGHT | secrets)
    with open_db(campaign_db_path(settings, game.slug)) as db:
        raw = db.execute("SELECT raw_reply FROM turns").fetchone()[0]
    first, second = raw.split(turn_service.CORRECTION_MARK)
    assert "You solve it" in first and "You fail" in second and SECRET in second
    log = game.client.get(f"/api/campaigns/{game.slug}/log").text
    assert SECRET not in json.dumps(turn) + caplog.text + log
