"""Worlds with the places of a blueprint: where they are, and the land around them."""

from __future__ import annotations

from hashlib import sha256
from itertools import count

import pytest

from app.schemas.blueprint import Blueprint
from app.schemas.world_layout import Layout
from app.services import blueprint_service, world_layout
from app.services import world_generator as generator
from app.services.hexgrid import distance, in_range, neighbours, walk
from app.services.world_atlas import AnchoredAtlas, Atlas
from tests.test_blueprints import draft

SEEDS = range(8)
PRESETS = ("the_dark_lighthouse", "the_glass_caravan")
TOWN = {"name": "Town", "type": "settlement"}


def blueprint(*locations, start="Town", **options):
    parts = {"locations": [TOWN, *locations], "start": {"location": start, **options}}
    return Blueprint.model_validate(draft(**parts))


def place(name, type="poi", parent="", **pin):
    return {"name": name, "type": type, "parent": parent, "map": pin}


def world(source, seed=42):
    return AnchoredAtlas(seed, world_layout.plan(source, seed))


def spots(atlas):
    return {item.name: (item.q, item.r) for item in atlas.layout.places}


# --- Where things are --------------------------------------------------------


def test_only_places_on_the_map_make_an_anchored_world():
    assert not world_layout.is_anchored(blueprint())
    assert world_layout.is_anchored(blueprint(place("Mill")))


@pytest.mark.parametrize("seed", SEEDS)
def test_places_are_where_the_author_put_them(seed):
    source = blueprint(
        # Listed before what it is measured from.
        place("Cave", direction="E", distance=3, **{"from": "mill"}),
        place("Mill", direction="N", distance=5),
        place("Cellar", **{"from": "Mill"}),
        place("Far", at={"q": -4, "r": 9}, direction="E", distance=1, **{"from": "Mill"}),
    )
    atlas = world(source, seed)
    start = atlas.find_start(None)
    assert start == Atlas(seed).find_start(None)
    mill = walk(start, "N", 5)[-1]
    assert spots(atlas) == {
        "Town": start,
        "Mill": mill,
        "Cellar": mill,
        "Cave": walk(mill, "E", 3)[-1],
        "Far": (start[0] - 4, start[1] + 9),
    }


def test_the_start_is_never_measured_from_anything():
    atlas = world(blueprint(place("Mill", at={"q": 50, "r": 0}), start="Mill"))
    assert spots(atlas)["Mill"] == atlas.find_start(None)


@pytest.mark.parametrize(
    "pin",
    [{}, {"kind": "cave"}, {"direction": "N"}, {"distance": 4}, {"from": "Gone", "distance": 0}],
)
def test_places_without_a_position_stay_off_the_map(pin):
    source = blueprint(place("Mill", **pin), place("Inn", **{"from": "Mill"}))
    assert set(spots(world(source))) == {"Town"}


def test_regions_without_a_position_are_around_the_start():
    source = blueprint(
        place("Fen", "region", terrain="swamp"),
        place("Waste", "region", radius=5, **{"from": "Fen"}),
        place("Lost", "region", **{"from": "Gone"}),
        place("Hill", direction="E", distance=2, **{"from": "Lost"}),
    )
    atlas = world(source)
    start, radius = atlas.find_start(None), world_layout.DEFAULT_RADIUS
    regions = [(item.name, item.radius, (item.q, item.r)) for item in atlas.layout.regions]
    assert regions == [("Fen", radius, start), ("Waste", 5, start), ("Lost", radius, start)]
    assert spots(atlas)["Hill"] == walk(start, "E", 2)[-1]


def test_the_longest_chain_stays_inside_the_world():
    chain = [place("P0", at={"q": 1000, "r": 0})]
    for number in range(1, 149):
        chain.append(
            place(f"P{number}", direction="E", distance=40, **{"from": f"P{number - 1}"})
        )
    assert len(spots(world(blueprint(*chain)))) == 150


# --- The land ----------------------------------------------------------------


@pytest.mark.parametrize("seed", SEEDS)
def test_what_decides_the_land(seed):
    source = blueprint(
        place("Waste", "region", terrain="desert", radius=6),
        place("Fen", "region", terrain="swamp", radius=2, direction="E", distance=4),
        # Its own terrain comes before what its kind needs.
        place("Peak", kind="harbor", terrain="mountains", direction="W", distance=2),
        # What its kind needs comes before its region.
        place("Port", kind="harbor", parent="Waste", direction="W", distance=5),
        # On the map it is in one region, but the author says that it belongs to another.
        place("Well", parent="Waste", direction="E", distance=4),
        # Beyond the radius of its region.
        place("Gate", parent="Waste", direction="N", distance=15),
        place("Camp", direction="NE", distance=4),
        terrain="tundra",
    )
    atlas = world(source, seed)
    assert {name: atlas.terrain_at(spot) for name, spot in spots(atlas).items()} == {
        "Town": "tundra",
        "Peak": "mountains",
        "Port": "coast",
        "Well": "desert",
        "Gate": "desert",
        "Camp": "desert",
    }
    # The smaller region lies on top of the larger one.
    assert atlas.terrain_at(walk(atlas.find_start(None), "E", 5)[-1]) == "swamp"


def test_the_start_has_its_own_terrain_before_that_of_the_world():
    atlas = world(blueprint(place("Mill", terrain="swamp"), start="Mill", terrain="desert"))
    assert atlas.terrain_at(atlas.find_start(None)) == "swamp"


def test_a_missing_start_terrain_is_made_instead_of_refused():
    seed = next(n for n in count() if generator.find_start(n, "tundra") is None)
    atlas = world(blueprint(place("Mill"), terrain="tundra"), seed)
    assert atlas.terrain_at(atlas.find_start(None)) == "tundra"


@pytest.mark.parametrize("seed", range(30))
def test_harbors_have_water_and_places_have_land(seed):
    # Something on every side of the harbor but one.
    houses = [
        place(f"House {side}", direction=side, distance=1, **{"from": "Port"})
        for side in ("NE", "E", "SE", "SW", "W")
    ]
    atlas = world(blueprint(place("Port", kind="harbor", direction="E", distance=4), *houses), seed)
    found = spots(atlas)
    assert atlas.terrain_at(found["Port"]) == "coast"
    assert "water" in {atlas.terrain_at(near) for near in neighbours(found["Port"])}
    assert all(atlas.terrain_at(spot) != "water" for spot in found.values())


@pytest.mark.parametrize("seed", range(30))
def test_only_land_beside_a_place_is_changed(seed):
    port = place("Port", kind="harbor", direction="E", distance=6)
    atlas, plain = world(blueprint(port, terrain="desert"), seed), Atlas(seed)
    places = set(spots(atlas).values())
    for spot in in_range(atlas.find_start(None), 12):
        if min(distance(spot, item) for item in places) > 1:
            assert atlas.terrain_at(spot) == plain.terrain_at(spot)
        elif spot not in places and atlas.terrain_at(spot) != "water":
            is_shore = any(atlas.terrain_at(near) == "water" for near in neighbours(spot))
            assert (atlas.terrain_at(spot) == "coast") == is_shore


@pytest.mark.parametrize("seed", SEEDS)
def test_a_region_of_coast_keeps_its_sea(seed):
    shore = place("Shore", "region", terrain="coast", radius=6)
    atlas = world(blueprint(shore, terrain="coast"), seed)
    area = in_range(atlas.find_start(None), 6)
    assert {atlas.terrain_at(spot) for spot in area} == {"coast", "water"}


# --- The rest of the map -----------------------------------------------------


@pytest.mark.parametrize("name", PRESETS)
@pytest.mark.parametrize("seed", SEEDS)
def test_the_whole_map_agrees_about_the_land(name, seed):
    atlas = world(blueprint_service.get_preset(name), seed)
    start, authored = atlas.find_start(None), set(spots(atlas).values())
    weather, places = generator.TABLES["weather"], generator.TABLES["places"]
    for spot in in_range(start, 14):
        terrain, found = atlas.terrain_at(spot), atlas.place_at(spot)
        assert (atlas.realm_at(spot) is None) == (terrain == "water")
        assert (atlas.hours_to_enter(spot) is None) == (terrain == "water")
        assert atlas.hours_to_enter(spot, boat=True) is not None
        assert atlas.weather_at(spot, 3) in weather.get(terrain, weather["other"])
        assert found is None or (spot not in authored and found.kind in places[terrain])
    for spot in in_range(start, 7):
        if route := atlas.find_route(start, spot):
            assert route[-1] == spot
            steps = zip([start, *route], route, strict=False)
            assert all(distance(a, b) == 1 for a, b in steps)
            assert all(atlas.terrain_at(item) != "water" for item in route)


def test_routes_are_those_of_the_generator_where_nothing_has_changed():
    plain, start = Atlas(42), Atlas(42).find_start(None)
    here = {"q": start[0], "r": start[1]}
    atlas = AnchoredAtlas(42, Layout(start=here, places=[], regions=[], terrain=[]))
    for spot in in_range(start, 7):
        for boat in (False, True):
            route = plain.find_route(start, spot, boat=boat)
            assert atlas.find_route(start, spot, boat=boat) == route


# --- Choosing a seed ---------------------------------------------------------


@pytest.mark.parametrize("name", PRESETS)
def test_the_best_seed_is_chosen(name, monkeypatch):
    monkeypatch.setattr(world_layout, "SEARCH_SECONDS", 1000)
    source, seeds = blueprint_service.get_preset(name), range(100, 130)
    scores = {n: world_layout.conflicts(n, world_layout.plan(source, n)) for n in seeds}
    # The first of the best.
    best = min(scores, key=scores.get)
    assert world_layout.find(source, seeds) == (best, world_layout.plan(source, best))


def test_the_search_ends_when_nothing_is_better_or_time_is_up(monkeypatch):
    seeds = iter(range(60))
    # Nothing is asked of the land, so the first world fits.
    assert world_layout.find(blueprint(place("Mill")), seeds)[0] == 0 and next(seeds) == 1
    monkeypatch.setattr(world_layout, "SEARCH_SECONDS", -1)
    preset = blueprint_service.get_preset("the_glass_caravan")
    assert world_layout.find(preset, seeds)[0] == 2 and next(seeds) == 3


# --- Shipped maps ------------------------------------------------------------

# As stored in a campaign, so that better placing of new worlds changes nothing here.
STORED = {
    "start": {"q": 1, "r": -2},
    "places": [{"name": "Port", "kind": "harbor", "q": 1, "r": -2, "known": True}],
    "regions": [
        {"name": "Waste", "q": 4, "r": 0, "radius": 5, "terrain": "desert"},
        {"name": "Fen", "q": 6, "r": 0, "radius": 2, "terrain": "swamp"},
        {"name": "Shore", "q": -7, "r": 2, "radius": 4, "terrain": "coast"},
        {"name": "Vale", "q": 0, "r": 9, "radius": 3, "terrain": None},
    ],
    "terrain": [
        {"q": 1, "r": -2, "terrain": "coast"},
        {"q": 0, "r": -2, "terrain": "water"},
    ],
}
# Changing these redraws the maps of existing campaigns, so never edit a line here.
SHIPPED = {
    0: "1bf35329c0d26288645a21477b41bdda1c26488a37ea8717542c8f79864ee760",
    42: "9e8c06805ef9366e6dba44107ee8e72252507f085eb47de9d50b9aef489e70dd",
    generator.MAX_SEED: "fd38dee8647eed31a9ab6724269e4aeca426f36f07f869f783fb577a99539934",
}


@pytest.mark.parametrize("seed", SHIPPED)
def test_shipped_anchored_worlds_never_change(seed):
    atlas = AnchoredAtlas(seed, Layout.model_validate(STORED))
    lines = []
    for spot in in_range((1, -2), 15):
        facts = (
            spot,
            atlas.terrain_at(spot),
            atlas.realm_at(spot),
            atlas.place_at(spot),
            atlas.home_at(spot),
            atlas.weather_at(spot, 5),
        )
        lines.append(repr(facts))
    assert sha256("\n".join(lines).encode()).hexdigest() == SHIPPED[seed]
