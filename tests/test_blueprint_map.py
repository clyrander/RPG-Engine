"""The preview of a blueprint's world, and the warnings about where its places ended up."""

from __future__ import annotations

import pytest

from app.services import blueprint_service, world_service
from app.services.hexgrid import distance
from tests.test_blueprints import (
    API,
    CAMPAIGNS,
    MAIN,
    SECRET,
    assert_nothing_was_made,
    draft,
    full,
    make,
    paths,
)
from tests.test_campaign_wizard import seed_without
from tests.test_world_layout import PRESETS, TOWN, place


def preview(client, blueprint, *, status=200):
    response = client.post(f"{API}/map", json=blueprint)
    assert response.status_code == status, response.text
    return response.json()


def preset(name):
    return blueprint_service.get_preset(name).model_dump(mode="json", by_alias=True)


def pinned(*places, **start):
    options = {"location": "Town", "seed": 42, **start}
    return draft(locations=[TOWN, *places], start=options)


def warnings(client, *places, **start):
    return preview(client, pinned(*places, **start))["warnings"]


# --- The same world as Create ------------------------------------------------


@pytest.mark.parametrize("name", [*PRESETS, None])
def test_the_preview_is_the_world_that_is_made(client, name):
    source = preset(name) if name else draft(start={"terrain": "coast"})
    shown = preview(client, source)
    # As the wizard does it, with the seed of the preview.
    source["start"] = {**source["start"], "seed": shown["seed"]}
    assert preview(client, source) == shown
    slug = make(client, source)["slug"]
    made = client.get(f"{CAMPAIGNS}/{slug}/world").json()["map"]
    assert (made["seed"], made["position"]) == (shown["seed"], shown["position"])
    assert made["terrain"] == shown["terrain"] == source["start"]["terrain"]
    land = {(item["q"], item["r"]): item["terrain"] for item in shown["hexes"]}
    assert all(land[item["q"], item["r"]] == item["terrain"] for item in made["hexes"])
    marks = [{key: item[key] for key in ("name", "kind", "q", "r")} for item in made["landmarks"]]
    assert all(item in marks for item in shown["places"])
    assert bool(shown["places"]) == bool(name)


def test_a_typed_seed_is_kept_and_its_missing_terrain_is_made(client):
    seed = seed_without("tundra")
    mill = place("Mill", direction="E", distance=2)
    shown = preview(client, pinned(mill, seed=seed, terrain="tundra"))
    assert (shown["seed"], shown["terrain"], shown["warnings"]) == (seed, "tundra", [])
    # Without places there is nothing to fit the land to, so Create refuses it too.
    plain = draft(start={"seed": seed, "terrain": "tundra"})
    assert "no tundra" in preview(client, plain, status=409)["error"]["message"]
    make(client, plain, status=409)


def test_the_map_grows_to_show_known_places_only(client):
    def radius(*places):
        shown = preview(client, pinned(*places))
        start = shown["position"]["q"], shown["position"]["r"]
        return max(distance(start, (item["q"], item["r"])) for item in shown["hexes"])

    near, far = place("Mill", direction="E", distance=8), place("Far", direction="W", distance=30)
    assert radius(place("Mill", direction="E", distance=2)) == world_service.PREVIEW_RADIUS
    assert radius(near) == radius(near, far) == 8
    assert radius({**near, "known": False}) == world_service.PREVIEW_RADIUS
    assert {item["name"] for item in preview(client, pinned(far))["places"]} == {"Town", "Far"}


def test_what_cannot_become_a_world_is_refused(client, settings):
    circle = place("Mill", direction="E", distance=1, **{"from": "Mill"})
    error = preview(client, pinned(circle), status=422)["error"]
    assert error["code"] == "invalid_blueprint"
    preview(client, pinned(world=False), status=409)
    preview(client, draft(start={"seed": -1}), status=422)
    preview(client, full())
    assert_nothing_was_made(client, settings)


# --- Warnings ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("places", "start", "path", "text"),
    [
        ([place("Mill", kind="cave")], {}, "locations.1.map", "left off the map"),
        (
            [place(name, direction="E", distance=2) for name in ("Mill", "Inn")],
            {},
            "locations.2.map",
            'same hex as "Mill"',
        ),
        ([place("Mill", at={"q": 0, "r": 0})], {}, "locations.1.map", 'same hex as "Town"'),
        (
            [
                place("Mill", terrain="desert", direction="E", distance=2),
                place("Inn", terrain="swamp", **{"from": "Mill"}),
            ],
            {},
            "locations.2.map",
            "needs swamp, but its hex became desert",
        ),
        (
            [
                place("Fen", "region", terrain="swamp", radius=2),
                place("Mill", parent="Fen", direction="E", distance=6),
            ],
            {},
            "locations.2.map",
            "beyond its radius of 2",
        ),
        (
            [place("Port", kind="harbor")],
            {"location": "Port", "terrain": "desert"},
            "start.terrain",
            "begins in coast instead",
        ),
    ],
)
def test_surprises_are_warned_about(client, places, start, path, text):
    (found,) = warnings(client, *places, **start)
    assert found["path"] == path and text in found["message"] and not found["spoiler"]


def test_what_the_author_asked_for_is_no_surprise(client):
    places = [
        place("Fen", "region", terrain="swamp", radius=4),
        place("Mill", parent="Fen", direction="E", distance=4),
        place("Cellar", **{"from": "Mill"}),
        place("Attic", distance=0, **{"from": "Mill"}),
        {"name": "Somewhere"},
    ]
    assert warnings(client, *places) == []


def test_the_dark_lighthouse_has_no_warnings(client):
    assert preview(client, preset("the_dark_lighthouse"))["warnings"] == []


# --- Secrets -----------------------------------------------------------------


def test_hidden_places_are_neither_shown_nor_logged(client, caplog):
    caplog.set_level("DEBUG")
    response = client.post(f"{API}/map", json=full())
    assert response.status_code == 200 and SECRET not in response.text
    bad = draft(story={"main": {**MAIN, "hook": ""}}, premise=SECRET)
    assert client.post(f"{API}/map", json=bad).status_code == 422
    assert SECRET not in caplog.text


def test_warnings_that_tell_something_hidden_are_marked(client):
    def hidden(name, **pin):
        return {**place(name, **pin), "known": False}

    lost = hidden("Lost", kind="cave")
    # The hidden one comes first, so the known one is what the warnings are about.
    lair = hidden("Lair", terrain="desert", direction="E", distance=2)
    mill = place("Mill", terrain="swamp", direction="E", distance=2)
    found = warnings(client, lost, lair, mill)
    assert paths(found) == ["locations.1.map", "locations.3.map", "locations.3.map"]
    assert all(item["spoiler"] for item in found)
    region = {**place("Fen", "region", terrain="swamp", radius=1), "known": False}
    (outside,) = warnings(client, region, place("Mill", parent="Fen", direction="E", distance=5))
    assert outside["spoiler"]
