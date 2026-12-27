"""The one place that map data is read from, and that worlds look the same through it."""

from __future__ import annotations

import ast
import json
from hashlib import sha256

import pytest

from app.config import PROJECT_ROOT
from app.schemas.state import CampaignState
from app.services import world_brief, world_service
from app.services import world_generator as generator
from app.services.hexgrid import in_range
from app.services.world_atlas import Atlas
from tests.test_world_storage import conn  # noqa: F401
from tests.test_world_turns import tell  # noqa: F401

MAP_FUNCTIONS = {
    name for name, value in vars(Atlas).items() if callable(value) and not name.startswith("_")
}

# What a short journey shows the player and the Dungeon Master. Changing these means that
# existing campaigns look different, so never edit a line here.
JOURNEYS = {
    0: "7873f32c376533aeb38e5407304e10f04d0ad1412ffaf62940071e531feac7a7",
    7: "783a741a2c6832933d362eaf71600451a0886b6e2483ae08d80439a46b6e664d",
    42: "be26df07b97c0de2320a7407b752739970cfe5c0e8044375530fcba707172299",
}


@pytest.mark.parametrize("seed", JOURNEYS)
def test_shipped_worlds_look_the_same_in_play(game, call, tell, monkeypatch, seed):  # noqa: F811
    monkeypatch.setattr(world_service, "_new_seed", lambda: seed)
    call("POST", "/world", {"replace": True}, status=201)
    seen = []
    for changes in (
        {"travel": {"direction": "NE", "distance": 2}},
        {"travel": {"direction": "W", "distance": 5, "boat": True}, "hours_passed": 48},
        {"travel": {"direction": "S", "distance": 9}},
        {},
    ):
        notes = tell(**changes)
        view = call("GET", "/world")["map"]
        # The texts of events may change.
        for rumor in view["rumors"]:
            del rumor["text"]
        prompt = game.prompt().split("World:\n")[1].split("\n\n")[0]
        seen.append([notes, view, prompt.split("\nRumors people")[0]])
    text = json.dumps(seen, sort_keys=True)
    assert sha256(text.encode()).hexdigest() == JOURNEYS[seed]


@pytest.mark.parametrize("seed", [0, 42, generator.MAX_SEED])
def test_the_atlas_agrees_with_the_generator(seed):
    atlas = Atlas(seed)
    assert (atlas.seed, atlas.version) == (seed, 1)
    for terrain in (None, "coast", "tundra"):
        assert atlas.find_start(terrain) == generator.find_start(seed, terrain)
    start = atlas.find_start(None)
    for place in in_range(start, 6):
        assert atlas.terrain_at(place) == generator.terrain_at(seed, place)
        assert atlas.place_at(place) == generator.place_at(seed, place)
        assert atlas.home_at(place) == generator.home_at(seed, place)
        assert atlas.weather_at(place, 3) == generator.weather_at(seed, place, 3)
        cell = atlas.realm_at(place)
        assert cell == generator.realm_at(seed, place)
        if cell is not None:
            assert atlas.realm_info(cell) == generator.realm_info(seed, cell)
            other = (cell[0] + 1, cell[1])
            assert atlas.base_tension(cell, other) == generator.base_tension(seed, cell, other)
        for boat in (False, True):
            hours = generator.hours_to_enter(seed, place, boat=boat)
            assert atlas.hours_to_enter(place, boat=boat) == hours
            route = generator.find_route(seed, start, place, boat=boat)
            assert atlas.find_route(start, place, boat=boat) == route


def test_a_campaign_has_the_atlas_of_its_world(conn):  # noqa: F811
    world = world_service.read_world(conn)
    assert world_service.read_atlas(conn) == Atlas(world.seed)
    assert world.generator_version == Atlas(world.seed).version
    conn.execute("DELETE FROM world")
    assert world_service.read_atlas(conn) is None


def test_a_world_is_never_described_without_its_atlas():
    state = CampaignState(items=[], npcs=[], journal=[])
    assert world_brief.describe(state, None) is None
    with pytest.raises(ValueError, match="atlas"):
        world_brief.describe(state.model_copy(update={"world_seed": 42}), None)


def direct_uses(source: str) -> set[str]:
    """The map functions that a module takes from the generator, whatever it calls it."""
    tree = ast.parse(source)
    names, found = set(), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for item in node.names:
                if item.name == "world_generator":
                    names.add(item.asname or item.name)
                elif node.module == "app.services.world_generator":
                    found |= {item.name} & MAP_FUNCTIONS
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            if node.value.id in names:
                found |= {node.attr} & MAP_FUNCTIONS
    return found


def test_only_the_atlas_asks_the_generator_about_the_map():
    # The check itself works.
    imported = "from app.services import world_generator as g\ng.terrain_at(1, (0, 0))"
    assert direct_uses(imported) == {"terrain_at"}
    assert direct_uses("from app.services.world_generator import find_route") == {"find_route"}
    uses = {
        path.name: found
        for path in (PROJECT_ROOT / "app").rglob("*.py")
        if path.name != "world_atlas.py"
        and (found := direct_uses(path.read_text(encoding="utf-8")))
    }
    assert uses == {}
