"""Travel, new places and the clock, as reported by the Dungeon Master."""

from __future__ import annotations

import pytest

from app.schemas.state import StateChanges
from app.services import world_generator as generator
from app.services import world_service
from app.services.hexgrid import distance, walk

SEED = 42


@pytest.fixture
def world(call, monkeypatch):
    """The map of a known world, where the party starts in a forest at (0, 0)."""
    monkeypatch.setattr(world_service, "_new_seed", lambda: SEED)
    call("POST", "/world", {"replace": True}, status=201)
    return lambda: call("GET", "/world")["map"]


@pytest.fixture
def tell(game):
    """Play a turn with these changes and return the lines the app added."""
    count = iter(range(1, 100))

    def send(**changes):
        game.answer("The road winds on.", **changes)
        response = game.play(f"turn-{next(count):04}")
        assert response.status_code == 200, response.text
        return [m["text"] for m in response.json()["messages"] if m["type"] == "dice_check"]

    return send


def spot(view):
    return view["position"]["q"], view["position"]["r"]


def test_travel_takes_time_and_discovers(tell, world):
    (note,) = tell(travel={"direction": "north-east", "distance": 2})
    view = world()
    assert spot(view) == (2, -2)
    hours = sum(generator.hours_to_enter(SEED, place) for place in ((1, -1), (2, -2)))
    assert note == f"Travelled 2 hexes NE (12 miles), {hours} hours on the way"
    assert view["time"] == world_service.describe_time(8 * 60 + hours * 60)
    assert sum(item["visited"] for item in view["hexes"]) == 3


def test_travel_to_a_place_by_name(tell, world):
    target = next(
        item
        for item in world()["landmarks"]
        if 0 < item["distance"] < 8
        and generator.find_route(SEED, (0, 0), (item["q"], item["r"])) is not None
    )
    tell(travel=target["name"].upper())
    assert spot(world()) == (target["q"], target["r"])


def test_unknown_places_move_nobody(tell, world):
    assert tell(travel={"to": "Atlantis"}) == [
        "Atlantis is not on the map, so the party stays where it is"
    ]
    assert spot(world()) == (0, 0)


def test_a_new_place_can_be_the_destination(tell, world):
    mill = {"name": "Old Mill", "kind": "Ruins", "direction": "W", "distance": 2, "note": "Burned"}
    tell(travel={"to": "the old mill"}, new_landmarks=[mill, "Crooked Sign"])
    view = world()
    assert spot(view) == (-2, 0)
    here = {item["name"]: item for item in view["landmarks"] if item["distance"] == 0}
    assert {"Old Mill", "Crooked Sign"} <= set(here)
    assert (here["Old Mill"]["kind"], here["Old Mill"]["note"]) == ("ruin", "Burned")
    # The same name again does not move it.
    tell(new_landmarks=[mill | {"distance": 9}])
    assert [i["distance"] for i in world()["landmarks"] if i["name"] == "Old Mill"] == [0]


def test_water_stops_the_party_without_a_boat(tell, world):
    path = walk((0, 0), "E", 40)
    shore = next(i for i, p in enumerate(path) if generator.terrain_at(SEED, p) == "water")
    (note,) = tell(travel={"direction": "E", "distance": shore + 1})
    assert note.endswith("Water blocks the way")
    assert spot(world()) == path[shore - 1]
    tell(travel={"direction": "E", "distance": 1, "boat": True})
    assert spot(world()) == path[shore]


def test_one_turn_only_goes_so_far(tell, world):
    (note,) = tell(travel={"direction": "S", "distance": 10**9})
    assert distance((0, 0), spot(world())) <= 40
    assert "left for later" in note or "blocks" in note


def test_the_clock(tell, world):
    tell()
    assert world()["time"] == "Day 1, 08:10"
    tell(hours_passed="1.5")
    assert world()["time"] == "Day 1, 09:40"
    tell(hours_passed=-5)
    assert world()["time"] == "Day 1, 09:50"
    tell(hours_passed=24)
    assert world()["time"] == "Day 2, 09:50"


@pytest.mark.parametrize(
    "bad",
    [
        {"travel": {"to": ["x"]}},
        {"travel": 7},
        {"travel": {"direction": "up"}},
        {"travel": {"q": 10**9, "r": 0}},
        {"new_landmarks": "mill"},
        {"new_landmarks": [{"kind": "ruin"}, 5, None]},
        {"new_landmarks": [{"name": "X", "distance": "far"}]},
        {"hours_passed": "a while"},
        {"hours_passed": True},
        {"hours_passed": {"hours": 2}},
    ],
)
def test_bad_entries_never_cost_the_other_changes(bad):
    changes = StateChanges.model_validate({"add_items": ["Rope"], **bad})
    assert [item.name for item in changes.add_items] == ["Rope"]
    assert (changes.travel, changes.new_landmarks, changes.hours_passed) == (None, [], None)


def test_good_landmarks_are_kept_beside_bad_ones():
    items = [{"kind": "ruin"}, "Mill", {"name": "Inn", "kind": "pub", "distance": "3.2"}]
    found = StateChanges.model_validate({"new_landmarks": items}).new_landmarks
    assert [(i.name, i.kind, i.distance) for i in found] == [("Mill", "other", 1), ("Inn", "other", 3)]


def test_the_players_own_move_wins(game, call, world):
    def handle(_request):
        call("POST", "/world/position", {"q": 5, "r": 5})
        return game.provider.reply

    game.answer("You walk.", travel={"direction": "W"}, add_items=["Rope"])
    game.provider.handle = handle
    assert "You moved the party" in game.play().json()["messages"][-1]["text"]
    assert spot(world()) == (5, 5)
    assert call("GET", "/state")["items"][0]["name"] == "Rope"
