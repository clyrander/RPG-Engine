"""Undoing travel, and what the Dungeon Master is told about the world."""

from __future__ import annotations

import json

from app.services import world_brief
from tests.test_world_turns import spot, tell, world  # noqa: F401


def system_prompt(game):
    return json.loads(game.provider.requests[-1].content)["messages"][0]["content"]


def test_undo_and_regenerate_restore_the_map(game, call, tell, world):  # noqa: F811
    before = world()
    tell(travel={"direction": "W", "distance": 3}, new_landmarks=["Old Mill"], hours_passed=30)
    after = world()
    assert after != before
    game.answer("You stay.")
    body = {"client_turn_id": "turn-9999"}
    call("POST", "/turns/turn-0001/regenerate", body)
    assert spot(world()) == (0, 0)
    assert world()["landmarks"] == before["landmarks"]
    call("POST", "/turns/turn-9999/undo", {}, status=204)
    assert world() == before


def test_undo_warns_about_places_edited_since(call, tell, world):  # noqa: F811
    tell(new_landmarks=["Old Mill"])
    assert call("GET", "/state")["undo"]["warning"] is None
    mill = next(item for item in world()["landmarks"] if item["name"] == "Old Mill")
    call("PATCH", f"/world/landmarks/{mill['id']}", {"note": "Mine"})
    assert "places" in call("GET", "/state")["undo"]["warning"]


def test_the_prompt_describes_what_is_near(game, call, tell, world):  # noqa: F811
    far = {"name": "Far Keep", "q": 90, "r": 0}
    call("POST", "/world/landmarks", far, status=201)
    call("POST", "/world/landmarks", {"name": "Near Inn", "q": 0, "r": 2}, status=201)
    tell()
    prompt = game.prompt()
    assert "Time: Day 1, 08:00. Weather: " in prompt
    assert "The party is in forest at hex (0, 0)" in prompt
    assert f"Realm: {world()['realms'][0]['name']}, a " in prompt
    assert "- Near Inn, other (2 hexes SE, 12 miles)" in prompt
    assert "Far Keep" not in prompt
    assert '"travel"' in system_prompt(game)


def test_the_description_is_limited(game, call, tell, world):  # noqa: F811
    for number in range(20):
        body = {"name": f"{number} " + "x" * 110, "q": 0, "r": 1, "note": "y" * 2000}
        call("POST", "/world/landmarks", body, status=201)
    tell()
    text = game.prompt().split("World:\n")[1].split("\n\n")[0]
    assert len(text) <= world_brief.MAX_WORLD


def test_nothing_is_said_while_the_world_is_off(game, call, tell, world):  # noqa: F811
    call("PATCH", "/world", {"enabled": False})
    assert tell(travel={"direction": "W"}, hours_passed=5) == []
    assert "World:" not in game.prompt()
    assert '"travel"' not in system_prompt(game)
    call("PATCH", "/world", {"enabled": True})
    assert (spot(world()), world()["time"]) == ((0, 0), "Day 1, 08:00")
