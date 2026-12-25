from __future__ import annotations

import json

import httpx
import pytest

from app.db.campaign_db import campaign_db_path
from app.db.connection import open_db
from app.services import memory_service, prompt_service, turn_service


@pytest.fixture(autouse=True)
def short_memory(monkeypatch):
    """Summarize as soon as there are four turns, keeping two."""
    monkeypatch.setattr(memory_service, "SUMMARIZE_AT_TURNS", 4)
    monkeypatch.setattr(memory_service, "KEEP_RECENT_TURNS", 2)


@pytest.fixture
def story(game):
    """Play numbered turns, answering any request for a summary."""
    game.summaries = []

    def handle(request):
        system, user = (m["content"] for m in json.loads(request.content)["messages"])
        if not system.startswith("You keep the memory"):
            game.prompts.append(user)
            return game.completion(json.dumps({"messages": [{"text": f"Reply {len(game.prompts)}"}]}))
        game.summaries.append(user)
        reply = game.memory(user) if callable(game.memory) else game.memory
        return reply if isinstance(reply, httpx.Response) else game.completion(reply)

    game.prompts, game.memory = [], "They met Mira."
    game.provider.handle = handle

    def play(*numbers):
        for number in numbers:
            response = game.play(f"turn-{number:04}", text=f"Action {number}")
            assert response.status_code == 200, response.text

    return play


def summary(call):
    return call("GET", "/summary")["text"]


def test_older_turns_are_summarized_and_leave_the_prompt(game, call, story):
    story(1, 2, 3)
    assert (game.summaries, summary(call)) == ([], "")
    story(4)
    (request,) = game.summaries
    assert "Action 1" in request and "Reply 2" in request and "Action 3" not in request
    assert summary(call) == "They met Mira."
    story(5)
    prompt = game.prompts[-1]
    assert "SUMMARY OF THE EARLIER STORY\nThey met Mira." in prompt
    assert "Action 2" not in prompt and "Action 3" in prompt and "Action 4" in prompt


def test_the_next_summary_builds_on_the_last(game, call, story):
    story(1, 2, 3, 4)
    game.memory = "They met Mira and sailed."
    story(5, 6)
    assert "SUMMARY SO FAR\nThey met Mira." in game.summaries[1]
    assert "Action 1" not in game.summaries[1] and "Action 3" in game.summaries[1]
    assert summary(call) == "They met Mira and sailed."


def test_undoing_past_a_summary_brings_back_the_last(game, call, story):
    story(1, 2, 3, 4)
    game.memory = "Second."
    story(5, 6)
    for number, expected in ((6, "Second."), (5, "Second."), (4, "They met Mira.")):
        call("POST", f"/turns/turn-{number:04}/undo", {}, status=204)
        assert summary(call) == expected


@pytest.mark.parametrize("reply", [httpx.Response(400), "<think>Hm</think>"])
def test_a_failed_summary_costs_nothing_and_is_tried_again(game, call, story, reply):
    game.memory = reply
    story(1, 2, 3, 4)
    assert summary(call) == ""
    game.memory = "They met Mira."
    story(5)
    assert "Action 1" in game.prompts[-1]
    assert summary(call) == "They met Mira."


def test_the_player_can_correct_the_summary(game, call, story):
    assert call("PATCH", "/summary", {"text": "x"}, status=404)["error"]["code"] == "not_found"
    story(1, 2, 3, 4)
    call("PATCH", "/summary", {"text": "They met Mina."})
    story(5)
    assert "They met Mina." in game.prompts[-1]


def test_an_edit_or_undo_meanwhile_drops_the_new_summary(game, call, story):
    story(1, 2, 3, 4)

    def edit_first(_request):
        call("PATCH", "/summary", {"text": "Mine."})
        return "Theirs."

    game.memory = edit_first
    story(5, 6)
    assert summary(call) == "Mine."


def test_old_campaigns_catch_up_in_batches(game, call, story, monkeypatch):
    monkeypatch.setattr(memory_service, "SUMMARIZE_AT_TURNS", 99)
    story(*range(1, 9))
    monkeypatch.setattr(memory_service, "SUMMARIZE_AT_TURNS", 3)
    monkeypatch.setattr(memory_service, "MAX_BATCH", 60)
    story(9)
    assert len(game.summaries) == memory_service.MAX_BATCHES
    assert "Action 1\n" in game.summaries[0] and "Action 3" not in game.summaries[0]
    assert "Action 3" in game.summaries[1]


def test_summaries_survive_export_and_import(game, call, story, settings):
    story(1, 2, 3, 4)
    url = f"/api/campaigns/{game.slug}/export"
    copy = game.client.post("/api/campaigns/import", content=game.client.get(url).content)
    slug = copy.json()["slug"]
    assert game.client.get(f"/api/campaigns/{slug}/summary").json()["text"] == "They met Mira."
    with open_db(campaign_db_path(settings, game.slug)) as db:
        db.execute("UPDATE story_summaries SET text = ?", ("x" * 9000,))
    bad = game.client.post("/api/campaigns/import", content=game.client.get(url).content)
    assert bad.status_code == 422


def test_limits_leave_no_gap_in_the_story():
    assert memory_service.SUMMARIZE_AT < prompt_service.MAX_HISTORY
    assert memory_service.KEEP_RECENT < memory_service.SUMMARIZE_AT
    assert turn_service.HISTORY_TURNS > 40
