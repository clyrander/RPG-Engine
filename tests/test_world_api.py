from __future__ import annotations

import re
from typing import get_args

import pytest

from app.db.campaign_db import campaign_db_path
from app.db.connection import open_db
from app.schemas.world import StartTerrain
from app.services.hexgrid import distance


@pytest.fixture
def world(call):
    """The map as the page gets it."""
    return lambda path="/world": call("GET", path)["map"]


@pytest.fixture
def db(game, settings):
    with open_db(campaign_db_path(settings, game.slug)) as conn:
        yield conn


def test_new_campaigns_have_a_world_unless_declined(client):
    for extra, enabled in (({}, True), ({"start_terrain": "coast"}, True), ({"world": False}, False)):
        body = {"display_name": "Veleria", **extra}
        slug = client.post("/api/campaigns", json=body).json()["slug"]
        view = client.get(f"/api/campaigns/{slug}/world").json()
        assert (view["enabled"], view["is_set_up"]) == (enabled, enabled)
        if "start_terrain" in extra:
            assert view["map"]["terrain"] == "coast"


def test_the_map_shows_only_what_is_known(world):
    view = world()
    here = view["position"]
    assert view["time"] == "Day 1, 08:00"
    # The start and the hexes beside it.
    assert len(view["hexes"]) == 7
    visited = [(item["q"], item["r"]) for item in view["hexes"] if item["visited"]]
    assert visited == [(here["q"], here["r"])]
    assert view["landmarks"][0]["distance"] == 0
    assert view["landmarks"][0]["direction"] is None
    assert view["realm_id"] == view["realms"][0]["id"]
    assert view["rumors"] == []


def test_the_map_can_be_centred_elsewhere(call, world):
    far = {"q": 300, "r": -200}
    call("POST", "/world/position", far)
    assert len(world()["hexes"]) == 7
    call("POST", "/world/position", {"q": 0, "r": 0})
    view = world("/world?q=300&r=-200&radius=1")
    assert view["center"] == far
    assert len(view["hexes"]) == 7
    assert all(distance((300, -200), (item["q"], item["r"])) <= 1 for item in view["hexes"])
    call("GET", "/world?radius=999", status=422)


def test_a_world_is_not_replaced_by_accident(call, world):
    before = world()
    assert call("POST", "/world", {}, status=409)["error"]["code"] == "conflict"
    assert world() == before
    after = call("POST", "/world", {"terrain": "forest", "replace": True}, status=201)["map"]
    assert after["terrain"] == "forest" and after["seed"] != before["seed"]


def test_the_world_can_be_turned_off_and_on(call, world):
    before = world()
    assert call("PATCH", "/world", {"enabled": False}) == {
        "enabled": False,
        "is_set_up": True,
        "map": None,
    }
    call("POST", "/world/position", {"q": 1, "r": 1}, status=409)
    assert call("PATCH", "/world", {"enabled": True})["map"] == before


def test_landmarks_can_be_edited(call, world):
    body = {"name": "Örjans kvarn", "kind": "other", "q": 2, "r": 3, "note": "Burned"}
    made = call("POST", "/world/landmarks", body, status=201)
    assert made["source"] == "player"
    call("POST", "/world/landmarks", body | {"name": "ÖRJANS  KVARN"}, status=409)
    changed = call("PATCH", f"/world/landmarks/{made['id']}", {"name": "Kvarnen"})
    assert (changed["name"], changed["note"]) == ("Kvarnen", "Burned")
    assert changed in world()["landmarks"]
    call("DELETE", f"/world/landmarks/{made['id']}", status=204)
    call("DELETE", f"/world/landmarks/{made['id']}", status=404)


def test_generated_places_can_only_be_renamed(call, world, db):
    db.execute("UPDATE world_landmarks SET source = 'generated'")
    place = world()["landmarks"][0]
    call("DELETE", f"/world/landmarks/{place['id']}", status=403)
    call("PATCH", f"/world/landmarks/{place['id']}", {"name": "Dimhamn"})
    assert world()["landmarks"][0]["name"] == "Dimhamn"


def test_realms_can_be_renamed(call, world):
    realm = world()["realms"][0]
    changed = call("PATCH", f"/world/realms/{realm['id']}", {"name": "Veleria"})
    assert changed == realm | {"name": "Veleria"}
    assert world()["realms"][0] == changed
    call("PATCH", "/world/realms/999", {"name": "X"}, status=404)
    call("PATCH", f"/world/realms/{realm['id']}", {"kind": "X"}, status=422)


def send_copy(game):
    exported = game.client.get(f"/api/campaigns/{game.slug}/export").content
    return game.client.post("/api/campaigns/import", content=exported)


def test_the_world_survives_export_and_import(game, world):
    copy = send_copy(game).json()["slug"]
    assert game.client.get(f"/api/campaigns/{copy}/world").json()["map"] == world()


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE world_landmarks SET kind = 'spaceship' WHERE id = 1",
        "UPDATE world_landmarks SET name_key = 'other' WHERE id = 1",
        "UPDATE world_realms SET name = '' WHERE id = 1",
        "UPDATE world SET generator_version = 99",
        "INSERT INTO world_events VALUES (1, 'party', 'Hi', 0, 0, 0, 1)",
    ],
)
def test_invalid_worlds_are_not_imported(game, db, change):
    db.execute(change)
    assert send_copy(game).status_code == 422


def test_the_forms_offer_every_start(game):
    def options(path, select):
        html = game.client.get(path).text.split(select)[1].split("</select>")[0]
        return set(re.findall(r'<option value="(\w+)">', html))

    every = set(get_args(StartTerrain))
    assert options("/campaigns/new", '<select id="start-terrain">') == every | {"none"}
    assert options(f"/play/{game.slug}", '<select name="terrain">') == every
