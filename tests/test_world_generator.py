from __future__ import annotations

import os
import subprocess
import sys
from collections import Counter
from hashlib import sha256
from typing import get_args

import pytest

from app.config import PROJECT_ROOT
from app.services import hexgrid
from app.services import world_generator as world

AREA = list(hexgrid.in_range((0, 0), 20))


def fingerprint(seed: int) -> str:
    """Everything the generator says about an area, as one checksum."""
    lines = [repr([world.base_tension(seed, (0, 0), (x, 1)) for x in range(9)])]
    for place in hexgrid.in_range((3, -7), 15):
        cell = world.realm_at(seed, place)
        facts = (
            place,
            world.terrain_at(seed, place),
            cell and world.realm_info(seed, cell),
            world.place_at(seed, place),
            world.home_at(seed, place),
            world.weather_at(seed, place, 5),
        )
        lines.append(repr(facts))
    return sha256("\n".join(lines).encode()).hexdigest()


# Changing these redraws the maps of existing campaigns, so never edit a line here.
SHIPPED = {
    0: "11731602c43ac66e28fb94b27cd7ecaf97cb40ae46c468dce40a099a585b8142",
    42: "e45676eaaa8b79cd3a73da9fcceba66c2c6c8f22a40f5dce41ff5cb39a703d29",
    world.MAX_SEED: "765e3860a1d1d352011c1a576e328e6875f87ab52b27a9b3f94a7bac913ee942",
}


@pytest.mark.parametrize("seed", SHIPPED)
def test_shipped_worlds_never_change(seed):
    assert fingerprint(seed) == SHIPPED[seed]


def test_the_world_is_the_same_in_another_process():
    code = "from tests.test_world_generator import fingerprint; print(fingerprint(42))"
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
        cwd=PROJECT_ROOT,
        env=os.environ | {"PYTHONHASHSEED": "123"},
    )
    assert result.stdout.strip() == fingerprint(42)


def test_worlds_have_varied_terrain_in_connected_areas():
    seen = Counter()
    for seed in range(12):
        terrain = {place: world.terrain_at(seed, place) for place in AREA}
        counts = Counter(terrain.values())
        assert counts["water"] < 0.7 * len(AREA)
        assert len(counts) >= 4
        # Neighbours are often alike, which they would not be by pure chance.
        pairs = [
            terrain[place] == terrain[near]
            for place in AREA
            for near in hexgrid.neighbours(place)
            if near in terrain
        ]
        assert sum(pairs) / len(pairs) > 0.4
        seen += counts
    assert set(seen) == set(get_args(world.Terrain))


def test_coast_is_exactly_the_land_beside_water():
    for place in AREA:
        terrain = world.terrain_at(42, place)
        near = {world.terrain_at(42, item) for item in hexgrid.neighbours(place)}
        if terrain != "water":
            assert (terrain == "coast") == ("water" in near)


def test_realms_and_places_cover_land_only():
    for seed in range(5):
        cells, places = Counter(), []
        for place in AREA:
            cell, found = world.realm_at(seed, place), world.place_at(seed, place)
            if world.terrain_at(seed, place) == "water":
                assert cell is None and found is None
            else:
                cells[cell] += 1
                places += [found] if found else []
        assert len(cells) >= 3 and len(places) >= 10
        assert {place.kind for place in places} <= set(get_args(world.PlaceKind))


def test_tension_is_the_same_from_both_sides():
    for x in range(-5, 5):
        tension = world.base_tension(42, (0, 0), (x, 3))
        assert tension == world.base_tension(42, (x, 3), (0, 0)) and 1 <= tension <= 9


@pytest.mark.parametrize("seed", range(20))
def test_a_start_is_on_land_that_can_be_left(seed):
    start = world.find_start(seed, None)
    assert world.terrain_at(seed, start) in world.GENTLE_TERRAIN
    hours = [world.hours_to_enter(seed, near) for near in hexgrid.neighbours(start)]
    assert sum(item is not None for item in hours) >= 3
    coast = world.find_start(seed, "coast")
    assert coast is None or world.terrain_at(seed, coast) == "coast"


# --- Routes ------------------------------------------------------------------


def test_routes_are_connected_fast_and_on_land():
    start = world.find_start(42, None)

    def hours(route):
        return sum(world.hours_to_enter(42, place) for place in route)

    found = 0
    for end in hexgrid.in_range(start, 8):
        route = world.find_route(42, start, end)
        if not route:
            continue
        found += 1
        assert route[-1] == end
        steps = zip([start, *route], route, strict=False)
        assert all(hexgrid.distance(a, b) == 1 for a, b in steps)
        assert all(world.terrain_at(42, place) != "water" for place in route)
        # The way back is as fast, apart from which end is entered.
        ends = world.hours_to_enter(42, end) - world.hours_to_enter(42, start)
        assert hours(route) - hours(world.find_route(42, end, start)) == ends
    assert found > 30


def test_water_needs_a_boat():
    start = world.find_start(42, "coast")
    water = next(p for p in hexgrid.neighbours(start) if world.terrain_at(42, p) == "water")
    assert world.find_route(42, start, water) is None
    assert world.find_route(42, start, water, boat=True) == [water]


def test_routes_have_limits():
    assert world.find_route(42, (0, 0), (0, 0)) == []
    assert world.find_route(42, (0, 0), (world.MAX_ROUTE_DISTANCE + 1, 0), boat=True) is None
    assert world.hours_to_enter(42, (hexgrid.MAX_COORDINATE + 1, 0), boat=True) is None
