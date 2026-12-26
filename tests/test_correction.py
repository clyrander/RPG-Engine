"""One chance for the LLM to correct a reply that contradicts the dice or cannot be saved."""

from __future__ import annotations

import json

import httpx
import pytest

from app.services import prompt_service, state_service, turn_service

ABILITIES = {"STR": 10, "DEX": 10, "CON": 10, "INT": 10, "WIS": 10, "CHA": 10}
SECRET = "zqxsecret"
PAID = {"currency_delta": {"gp": 5}}
INVALID = {"currency_delta": {"gp": 5}, "add_items": [{"name": "Rope", "quantity": -1}]}
WRONG_LINE = "Mira, Intelligence: 3 + 0 = 3 vs DC 10, failure (told as a success)"
RIGHT_LINE = "Mira, Intelligence: 3 + 0 = 3 vs DC 10, failure"


@pytest.fixture
def mira(call, monkeypatch):
    monkeypatch.setattr(turn_service, "_roll_dice", lambda: [3] + [15] * 9)
    body = {"name": "Mira", "class_name": "Fighter", "abilities": ABILITIES}
    return call("POST", "/characters", body, status=201)


def check(success=True, **changes):
    values = {"character": "Mira", "type": "ability", "ability": "INT", "dc": 10} | changes
    return {"type": "dice_check", "check": values | {"success": success}}


def reply(text, *checks, changes=None):
    return {"messages": [{"text": text}, *checks], "state_changes": changes or {}}


@pytest.fixture
def play(game, caplog):
    """Play a turn with these replies. Returns it and the reasons and outcomes in the log."""

    def send(*replies, turn_id="turn-0001"):
        caplog.clear()
        game.provider.requests.clear()
        game.provider.replies = [
            item
            if isinstance(item, httpx.Response)
            else game.completion(item if isinstance(item, str) else json.dumps(item))
            for item in replies
        ]
        response = game.play(turn_id)
        assert response.status_code == 200, response.text
        assert len(game.provider.requests) == len(replies)
        lines = [m for m in caplog.messages if m.startswith("correct_replies in")]
        logged = [dict(p.split("=") for p in m.split(": ")[1].split(" ")) for m in lines]
        return response.json(), [(item["reason"], item["outcome"]) for item in logged]

    return send


def texts(turn):
    return [message["text"] for message in turn["messages"]]


def earned(call):
    """Coins beyond those a new character brings."""
    return call("GET", "/state")["coins"]["total_cp"] - state_service.STARTING_CP


WRONG = reply("You solve it and get paid.", check(), changes=PAID)
RIGHT = reply("You fail to solve it.", check(False))


def test_a_story_that_contradicts_the_dice_is_told_again(game, call, mira, play):
    turn, logged = play(WRONG, RIGHT)
    assert logged == [("story_mismatch", "corrected")]
    assert texts(turn) == ["You fail to solve it.", RIGHT_LINE]
    assert (turn["parse_status"], turn["note"], earned(call)) == ("ok", None, 0)
    first, second = (json.loads(r.content)["messages"] for r in game.provider.requests)
    assert second[:2] == first and json.loads(second[2]["content"]) == WRONG
    assert (second[2]["role"], second[3]["role"]) == ("assistant", "user")
    assert WRONG_LINE in second[3]["content"]
    assert prompt_service.INVALID_STATE not in second[3]["content"]


def test_a_good_reply_costs_no_extra_request(mira, play):
    assert play(RIGHT)[1] == []


@pytest.mark.parametrize(
    ("answer", "outcome"),
    [
        (httpx.Response(400), "failed"),
        ("I am sorry, you are right.", "kept_invalid"),
        (reply("You fail.", check(False), changes=INVALID), "kept_invalid"),
        (reply("You solve it well.", check()), "kept_mismatch"),
        # Only the claim was changed, not the story.
        (reply("You solve it and get paid.", check(False)), "kept_mismatch"),
        (reply("You solve it.", check(dc=2)), "kept_changed_checks"),
        (reply("You solve it."), "kept_changed_checks"),
        (reply("You solve it.", check(None)), "kept_changed_checks"),
        (reply("You fail.", check(False), check()), "kept_changed_checks"),
    ],
)
def test_the_first_reply_is_kept_if_the_new_one_is_no_better(call, mira, play, answer, outcome):
    turn, logged = play(WRONG, answer)
    assert logged == [("story_mismatch", outcome)]
    assert texts(turn) == ["You solve it and get paid.", WRONG_LINE]
    assert (turn["status"], earned(call)) == ("complete", 500)
