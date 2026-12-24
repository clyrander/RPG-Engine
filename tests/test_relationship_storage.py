from __future__ import annotations

import pytest

from app.db.campaign_db import campaign_db_path
from app.db.connection import open_db

ABILITIES = {"STR": 8, "DEX": 14, "CON": 13, "INT": 10, "WIS": 12, "CHA": 18}
MAJOR = {"name": "Mira", "delta": 3, "kind": "major", "event": "Was rescued"}


@pytest.fixture
def db(game, settings):
    with open_db(campaign_db_path(settings, game.slug)) as conn:
        yield conn


def relationships(call):
    return call("GET", "/state")["relationships"]


# --- Undo and Regenerate -----------------------------------------------------


def test_undo_brings_back_scores_and_memories(game, call):
    game.answer("Fog.", relationship_updates=[MAJOR])
    game.play()
    before = relationships(call)
    game.answer("No!", relationship_updates=[MAJOR | {"delta": -4, "event": "Betrayed"}])
    game.play("turn-0002")
    assert relationships(call)[0]["score"] == -1
    call("POST", "/turns/turn-0002/undo", {}, status=204)
    assert relationships(call) == before


def test_regenerate_replaces_the_change(game, call):
    game.answer("Fog.", relationship_updates=[MAJOR])
    game.play()
    game.answer("Hm.", relationship_updates=[MAJOR | {"delta": -1, "event": "Lied"}])
    call("POST", "/turns/turn-0001/regenerate", {"client_turn_id": "turn-0002"})
    assert "Was rescued" not in game.prompt()
    (item,) = relationships(call)
    assert (item["score"], [event["text"] for event in item["events"]]) == (-1, ["Lied"])


def test_undo_warns_about_the_players_own_changes(game, call):
    game.answer("Fog.", relationship_updates=[MAJOR])
    game.play()
    path = f"/relationships/{relationships(call)[0]['id']}"
    call("PATCH", path, {"score": -5})
    assert "relationships" in call("GET", "/state")["undo"]["warning"]
    call("POST", "/turns/turn-0001/undo", {}, status=409)
    call("POST", "/turns/turn-0001/undo", {"discard_edits": True}, status=204)
    assert relationships(call) == []


@pytest.mark.parametrize(
    ("changes", "name"),
    [
        # Only the sheets go back, and with them the old name.
        ({"xp_award": 5}, "Bo"),
        # Only the relationships go back, while the new name stays.
        ({"relationship_updates": [MAJOR]}, "Björn"),
    ],
)
def test_undo_after_a_rename_keeps_names_together(game, call, changes, name):
    body = {"name": "Bo", "role": "companion", "class_name": "Bard", "abilities": ABILITIES}
    hero = call("POST", "/characters", body, status=201)
    call("POST", "/relationships", {"name": "Bo", "score": 4}, status=201)
    game.answer("Fog.", **changes)
    game.play()
    call("PATCH", f"/characters/{hero['id']}", {"name": "Björn"})
    call("POST", "/turns/turn-0001/undo", {"discard_edits": True}, status=204)
    state = call("GET", "/state")
    assert [item["name"] for item in state["characters"]] == [name]
    assert [item["name"] for item in state["relationships"]] == [name]


# --- Export and import -------------------------------------------------------


def copy(game):
    exported = game.client.get(f"/api/campaigns/{game.slug}/export").content
    return game.client.post("/api/campaigns/import", content=exported)


def test_relationships_survive_export_and_import(game, call):
    game.answer("Fog.", relationship_updates=[MAJOR])
    game.play()
    slug = copy(game).json()["slug"]
    state = game.client.get(f"/api/campaigns/{slug}/state").json()
    assert state["relationships"] == relationships(call)


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE relationships SET name_key = 'someone else'",
        "UPDATE relationships SET name = ''",
        "UPDATE relationships SET bond = 11",
        "UPDATE relationship_events SET text = ''",
        "UPDATE relationship_events SET text = hex(zeroblob(1000))",
    ],
)
def test_invalid_relationships_are_not_imported(game, db, sql):
    game.answer("Fog.", relationship_updates=[MAJOR])
    game.play()
    db.execute("PRAGMA ignore_check_constraints = ON")
    db.execute(sql)
    assert copy(game).status_code == 422
