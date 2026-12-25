from __future__ import annotations

import json

import pytest


@pytest.fixture
def edit(call):
    def send(messages, turn_id="turn-0001", *, status=200):
        return call("PATCH", f"/turns/{turn_id}", {"messages": messages}, status=status)

    return send


@pytest.fixture
def turn(game):
    messages = [
        {"speaker": "DM", "text": "Mira nods."},
        {"type": "dice_check", "text": "Goblin: 9 vs DC 5"},
        {"speaker": "Mira", "text": "Yes."},
    ]
    reply = {"messages": messages, "state_changes": {"currency_delta": {"gp": 1}}}
    game.provider.reply = game.completion(json.dumps(reply))
    return game.play().json()


def test_edited_text_replaces_the_answer(game, call, turn, edit):
    edited = edit({"0": " Mira shrugs. ", "2": "No."})
    texts = [message["text"] for message in edited["messages"]]
    assert texts == ["Mira shrugs.", "Goblin: 9 vs DC 5", "No."]
    assert game.turns() == [edited]
    assert call("GET", "/state")["coins"]["label"] == "1g"
    game.play("turn-0002")
    assert "Mira shrugs." in game.prompt() and "Mira nods." not in game.prompt()


def test_losing_an_edit_needs_consent(game, call, turn, edit):
    # Saving the same text is no edit.
    edit({"0": "Mira nods."})
    assert call("GET", "/state")["undo"]["warning"] is None
    edit({"0": "Mira shrugs."})
    assert "answer" in call("GET", "/state")["undo"]["warning"]
    body = {"client_turn_id": "turn-0002"}
    error = call("POST", "/turns/turn-0001/regenerate", body, status=409)["error"]
    assert error["code"] == "edits_would_be_lost"
    call("POST", "/turns/turn-0001/regenerate", body | {"discard_edits": True})
    assert call("GET", "/state")["undo"]["warning"] is None


@pytest.mark.parametrize("messages", [{"0": "Hm.", "1": "20!"}, {"0": "Hm.", "9": "x"}])
def test_dice_and_unknown_messages_change_nothing(game, turn, edit, messages):
    edit(messages, status=409)
    assert game.turns() == [turn]


def test_only_the_latest_turn_can_be_edited(game, turn, edit):
    game.play("turn-0002")
    assert "latest" in edit({"0": "Hm."}, status=409)["error"]["message"]
    edit({"0": "Hm."}, "turn-0009", status=404)


@pytest.mark.parametrize("messages", [{}, {"0": " "}, {"-1": "x"}, {"0": "x" * 20_001}])
def test_invalid_edits_are_rejected(turn, edit, messages):
    edit(messages, status=422)
