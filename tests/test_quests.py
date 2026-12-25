from __future__ import annotations

import json

import pytest

from app.db.campaign_db import campaign_db_path
from app.db.connection import open_db


@pytest.fixture
def db(game, settings):
    with open_db(campaign_db_path(settings, game.slug)) as conn:
        yield conn


@pytest.fixture
def quests(call):
    return lambda: [(q["title"], q["status"], q["note"]) for q in call("GET", "/state")["quests"]]


def texts(response):
    return [message["text"] for message in response.json()["messages"]]


def test_quests_follow_the_story_and_undo(game, call, quests):
    game.answer("Help!", quest_updates=[{"title": "Find the bell", "note": "Ask the smith"}])
    assert texts(game.play()) == ["Help!", "New quest: Find the bell"]
    # Progress alone is not announced, and a missing note keeps the old one.
    game.answer("Hm.", quest_updates=[{"title": "find the BELL"}])
    assert texts(game.play("turn-0002")) == ["Hm."]
    assert "Active quests:\n- Find the bell (Ask the smith)" in game.prompt()
    game.answer("Ding!", quest_updates=[{"title": "Find the bell", "status": "done"}])
    assert texts(game.play("turn-0003")) == ["Ding!", "Quest completed: Find the bell"]
    assert quests() == [("Find the bell", "completed", "Ask the smith")]
    game.answer("Quiet.")
    game.play("turn-0004")
    assert "Active quests:\n- none" in game.prompt()

    for number in (4, 3):
        call("POST", f"/turns/turn-000{number}/undo", {}, status=204)
    assert quests() == [("Find the bell", "active", "Ask the smith")]


def test_unreadable_quests_cost_the_turn_nothing(game, call, quests):
    updates = [{"note": "no title"}, "Find it", {"title": "Rest", "status": 5, "note": 7}]
    game.answer("Hm.", quest_updates=updates, currency_delta={"gp": 1})
    game.play()
    assert quests() == [("Rest", "active", "")]
    assert call("GET", "/state")["coins"]["label"] == "1g"


def test_the_player_can_edit_quests(game, call, quests):
    quest = call("POST", "/quests", {"title": "Find the bell"}, status=201)
    call("POST", "/quests", {"title": "FIND the bell"}, status=409)
    path = f"/quests/{quest['id']}"
    call("PATCH", path, {"status": "failed", "note": "Too late"})
    assert quests() == [("Find the bell", "failed", "Too late")]
    call("DELETE", path, status=204)
    assert quests() == []


def test_edits_are_only_lost_with_consent(game, call):
    game.answer("Help!", quest_updates=[{"title": "Find the bell"}])
    game.play()
    call("PATCH", "/quests/1", {"note": "Mine"})
    assert "quests" in call("GET", "/state")["undo"]["warning"]


def test_snapshots_from_before_quests_leave_them_alone(game, call, db, quests):
    game.play()
    for column in ("state_before", "state_after"):
        state = json.loads(db.execute(f"SELECT {column} FROM turns").fetchone()[0])
        del state["quests"]
        db.execute(f"UPDATE turns SET {column} = ?", (json.dumps(state),))
    call("POST", "/quests", {"title": "Find the bell"}, status=201)
    call("POST", "/turns/turn-0001/undo", {}, status=204)
    assert quests() == [("Find the bell", "active", "")]


def test_import_checks_quests(game, call, db, quests):
    call("POST", "/quests", {"title": "Find the bell"}, status=201)
    url = f"/api/campaigns/{game.slug}/export"
    copy = game.client.post("/api/campaigns/import", content=game.client.get(url).content)
    state = game.client.get(f"/api/campaigns/{copy.json()['slug']}/state").json()
    assert state["quests"] == call("GET", "/state")["quests"]
    db.execute("UPDATE quests SET title_key = 'other'")
    bad = game.client.post("/api/campaigns/import", content=game.client.get(url).content)
    assert bad.status_code == 422
