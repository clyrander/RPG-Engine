"""Fitting the prompt of a turn to the context."""

from __future__ import annotations

import pytest

from app.schemas.game import TurnOut
from app.schemas.notebook import MainPlot, Notebook
from app.schemas.state import CampaignState
from app.services import context_budget, prompt_service

SETTINGS = "/api/settings"
CAMPAIGN = {"display_name": "Veleria", "description": "", "system_tag": "dnd5e", "content_rating": "general"}
# In the order they are given up.
MARKS = ["JOURNAL", "PERSON", "SECRET", "QUEST", "ITEM", "SUMMARY", "STORY"]


def marked(mark, length=500):
    """Running text is cut from the start, so the mark is at the end."""
    return f"{'x' * length} {mark}-MARK"


def build(context, *, secret=500):
    truth = marked("SECRET", secret)
    plot = MainPlot(id=1, hook="h", truth=truth, actors=[], reveals=[], endings=[])
    named = {"id": 1, "name": "A", "name_key": "a"}
    quest = {"id": 1, "title": "Q", "title_key": "q", "status": "active"}
    state = CampaignState(
        items=[{**named, "quantity": 1, "note": marked("ITEM")}],
        npcs=[{**named, "note": marked("PERSON")}],
        journal=[{"id": 1, "turn_id": 1, "text": marked("JOURNAL"), "created_at": ""}],
        quests=[{**quest, "note": marked("QUEST", 400)}],
        notebook=Notebook(main=plot),
    )
    turn = TurnOut(
        id=1,
        client_turn_id="turn-0001",
        status="complete",
        kind="play",
        player_text=marked("STORY"),
        parse_status="ok",
        error=None,
        created_at="",
        messages=[],
        image=None,
        image_pending=False,
    )
    return prompt_service.build_prompt(
        CAMPAIGN,
        state,
        [turn],
        player_text="p" * 3000,
        dice_pool=[7],
        summary=marked("SUMMARY"),
        context=context,
    )


def test_parts_are_given_up_in_order_and_the_rules_never():
    steps = set()
    for context in range(8192, 2047, -32):
        prompt = build(context)
        system, user = (message["content"] for message in prompt.messages)
        gone = [f"{mark}-MARK" not in user for mark in MARKS]
        assert gone == sorted(gone, reverse=True), context
        steps.add(sum(gone))
        assert prompt_service.RULES in system and prompt_service.CONTENT_LIMITS in system
        assert "p" * 3000 in user and "D20 ROLLS FOR THIS TURN\n7" in user
        # The notebook and its rules are one unit.
        has_rules = prompt_service.NOTEBOOK_RULES in system
        assert has_rules == prompt.has_notebook == ("SECRET-MARK" in user)
        assert has_rules == ("YOUR SECRET NOTEBOOK" in user)
        fits = context_budget.prompt_size(prompt.messages) <= context_budget.room(context)
        assert (prompt.warning is None) == fits
        # Nothing that could go is left when the player is warned.
        assert fits or all(gone)
    assert steps == set(range(len(MARKS) + 1))


def test_an_unknown_or_large_context_changes_nothing():
    assert build(None) == build(100_000)
    assert build(None).warning is None


def test_the_warning_says_nothing_about_the_notebook():
    small, large = build(2048, secret=10), build(2048, secret=1100)
    assert small.warning and small == large
    assert "notebook" not in small.warning.lower()


def test_what_is_left_out_is_not_called_none():
    user = build(2048).messages[1]["content"]
    assert "Inventory:\n- left out for lack of room" in user
    assert "The campaign starts now" not in user


@pytest.mark.parametrize("context", [2048, 4096, 8192, 32_768])
def test_there_is_room_for_the_reply(context):
    used = context_budget.prompt_tokens(context)
    assert context - used == min(4096, context // 4)


def test_the_context_size_is_unset_by_default_and_can_be_removed(client):
    assert client.get(SETTINGS).json()["context_tokens"] is None
    for value in (8192, None):
        assert client.patch(SETTINGS, json={"context_tokens": value}).status_code == 200
        assert client.get(SETTINGS).json()["context_tokens"] == value
    for bad in (0, 100, -1, "many", 10**9):
        assert client.patch(SETTINGS, json={"context_tokens": bad}).status_code == 422
