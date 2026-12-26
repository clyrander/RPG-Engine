"""Playing with a small context: summaries, planning and replies that are cut off."""

from __future__ import annotations

import json

import httpx
import pytest

from app.schemas.notebook import Notebook
from app.services import memory_service, plot_service, prompt_service, turn_service


def set_context(game, value):
    response = game.client.patch("/api/settings", json={"context_tokens": value})
    assert response.status_code == 200


def action(number):
    # Two bytes for each letter.
    return f"Action {number:02}. {'å' * 400}"


# --- Summaries and planning --------------------------------------------------


@pytest.mark.parametrize("context", [None, 2048, 4096, 8192, 32_768, 200_000])
def test_summaries_start_before_the_history_is_full(context):
    limits = [memory_service.KEEP_RECENT, memory_service.SUMMARIZE_AT]
    scaled = [memory_service._scaled(limit, context) for limit in limits]
    assert 0 < scaled[0] < scaled[1] < prompt_service.history_limit(context)
    if context in (None, 200_000):
        assert scaled == limits


def test_no_turn_is_lost_between_the_story_and_the_summary(game):
    set_context(game, 8192)
    summaries, prompts = [], []

    def handle(request):
        system, user = (m["content"] for m in json.loads(request.content)["messages"])
        if system.startswith("You keep the memory"):
            summaries.append(user)
            # Shorter than usual, so that it fits in the reply.
            assert "at most 682 words" in system
            return game.completion("They met Mira.")
        prompts.append(user)
        return game.completion(json.dumps({"messages": [{"text": "Fog."}]}))

    game.provider.handle = handle
    for number in range(1, 13):
        known = "".join(summaries)
        assert game.play(f"turn-{number:04}", text=action(number)).status_code == 200
        for earlier in range(1, number):
            assert action(earlier) in known + prompts[-1], (number, earlier)
    # Without a known context, this story is far too short for a summary.
    assert len(summaries) >= 2


@pytest.mark.parametrize(("context", "gap"), [(None, False), (8192, True)])
def test_planning_waits_if_the_history_exceeds_the_budget(game, monkeypatch, context, gap):
    gaps = []

    def prepare(*_, has_gap, **__):
        gaps.append(has_gap)
        return Notebook()

    monkeypatch.setattr(plot_service, "prepare", prepare)
    monkeypatch.setattr(memory_service, "SUMMARIZE_AT", 10**9)
    set_context(game, context)
    for number in range(1, 9):
        assert game.play(f"turn-{number:04}", text=action(number)).status_code == 200
    assert (gaps[0], gaps[-1]) == (False, gap)


# --- Replies that are cut off ------------------------------------------------


def cut(content):
    choice = {"message": {"content": content}, "finish_reason": "length"}
    return httpx.Response(200, json={"choices": [choice], "usage": {"prompt_tokens": 1234}})


@pytest.mark.parametrize(
    ("content", "status"),
    [('{"messages": [{"text": "Mist."}]}', "ok"), ('{"messages": [{"text": "Mist', "raw_text")],
)
def test_a_reply_that_is_cut_off_has_a_note(game, content, status):
    game.provider.reply = cut(content)
    turn = game.play().json()
    assert (turn["status"], turn["parse_status"], turn["error"]) == ("complete", status, None)
    assert turn["note"] == game.turns()[0]["note"] == turn_service.CUT_OFF
    game.answer("Fog.")
    assert game.play("turn-0002").json()["note"] is None


def test_an_unreadable_cut_off_reply_says_why(game):
    game.provider.reply = cut('{"dm_notebook": {"facts": [')
    response = game.play()
    assert response.status_code == 502
    assert response.json()["error"]["message"] == turn_service.CUT_OFF_UNREADABLE
    (turn,) = game.turns()
    assert (turn["status"], turn["note"]) == ("failed", None)


def test_a_summary_that_is_cut_off_is_not_kept(game, call, monkeypatch):
    monkeypatch.setattr(memory_service, "SUMMARIZE_AT_TURNS", 2)
    monkeypatch.setattr(memory_service, "KEEP_RECENT_TURNS", 1)
    turn = game.completion('{"messages": [{"text": "Fog."}]}')
    game.provider.replies = [turn, turn, cut("They met")]
    game.play("turn-0001")
    game.play("turn-0002")
    assert len(game.provider.requests) == 3
    assert call("GET", "/summary")["text"] == ""
