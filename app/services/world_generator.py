"""The world as calculated from its seed: terrain, realms, places, weather and routes.

Pure calculations: no database, network or HTTP here. The same seed and hex always give the
same answer, so only what the party has found needs to be stored.

Changing any result here, or a list in app/data/world.json, redraws the maps of existing
campaigns. A new version of the generator must therefore live beside this one.
"""

from __future__ import annotations

import heapq
import json
import math
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from app.services.hexgrid import (
    ROW_HEIGHT,
    Hex,
    distance,
    in_bounds,
    in_range,
    neighbours,
    to_plane,
)

TABLES: dict[str, Any] = json.loads(
    (Path(__file__).resolve().parent.parent / "data" / "world.json").read_text(encoding="utf-8")
)
GENERATOR_VERSION = 1
# JavaScript reads integers exactly up to this.
MAX_SEED = 2**53 - 1

Terrain = Literal[
    "water", "coast", "grassland", "forest", "hills", "mountains", "swamp", "desert", "tundra"
]
PlaceKind = Literal[
    "town", "village", "harbor", "castle", "tower", "temple", "ruin", "cave", "camp", "other"
]
SETTLEMENTS = frozenset({"town", "village", "harbor"})

# Hours on foot to enter a hex. Easy terrain gives 24 miles in a day of 8 hours.
TRAVEL_HOURS: dict[str, int] = {
    "coast": 2,
    "grassland": 2,
    "forest": 3,
    "hills": 3,
    "desert": 3,
    "tundra": 3,
    "swamp": 4,
    "mountains": 4,
}
BOAT_HOURS = 1
# These bound the search for a route.
MAX_ROUTE_DISTANCE = 40
MAX_ROUTE_STEPS = 4_000

# Where a campaign can start when the player has no wish.
GENTLE_TERRAIN = frozenset({"grassland", "forest", "coast", "hills"})
START_RADIUS = 30

# In hexes: between the centres of realms, a cell with at most one place, and an area with
# the same weather.
REALM_SIZE = 14
PLACE_CELL = 4
WEATHER_SIZE = 10

# These keep different uses of the same hex independent.
_ELEVATION, _MOISTURE, _TEMPERATURE, _REALM, _PLACE, _WEATHER, _RELATION = range(1, 8)
_MASK = 2**64 - 1


# --- Deterministic numbers ---------------------------------------------------


def _mix(value: int) -> int:
    """SplitMix64. Python's hash() differs between runs for text, so it is not used."""
    value = (value + 0x9E3779B97F4A7C15) & _MASK
    value = ((value ^ (value >> 30)) * 0xBF58476D1CE4E5B9) & _MASK
    value = ((value ^ (value >> 27)) * 0x94D049BB133111EB) & _MASK
    return value ^ (value >> 31)


def number(seed: int, *parts: int) -> int:
    """64 bits that depend on every argument and their order."""
    value = _mix(seed & _MASK)
    for part in parts:
        value = _mix(value ^ (part & _MASK))
    return value


def _fraction(seed: int, *parts: int) -> float:
    return (number(seed, *parts) >> 11) / 2**53


def pick[T](options: Sequence[T], value: int) -> T:
    return options[value % len(options)]


# --- Terrain -----------------------------------------------------------------


def _noise(seed: int, salt: int, x: float, y: float) -> float:
    """Value noise: random numbers at whole coordinates, smoothed in between."""
    x0, y0 = math.floor(x), math.floor(y)
    fx, fy = x - x0, y - y0
    fx, fy = fx * fx * (3 - 2 * fx), fy * fy * (3 - 2 * fy)
    rows = (
        _fraction(seed, salt, x0, row) * (1 - fx) + _fraction(seed, salt, x0 + 1, row) * fx
        for row in (y0, y0 + 1)
    )
    top, below = rows
    return top * (1 - fy) + below * fy


def _layers(seed: int, salt: int, place: Hex, scale: float) -> float:
    """Large shapes with smaller ones on top, from 0 to 1."""
    x, y = to_plane(place)
    total = 0.0
    for octave, weight in enumerate((4, 2, 1)):
        size = scale / 2**octave
        total += weight * _noise(seed, salt * 16 + octave, x / size, y / size)
    return total / 7


@lru_cache(maxsize=20_000)
def _elevation(seed: int, place: Hex) -> float:
    return _layers(seed, _ELEVATION, place, 16)


def _is_water(seed: int, place: Hex) -> bool:
    return _elevation(seed, place) < 0.38


@lru_cache(maxsize=20_000)
def terrain_at(seed: int, place: Hex) -> Terrain:
    # Mountains raised while you wait. No permits were sought.
    if _is_water(seed, place):
        return "water"
    if any(_is_water(seed, near) for near in neighbours(place)):
        return "coast"
    height = _elevation(seed, place)
    if height > 0.68:
        return "mountains"
    if height > 0.6:
        return "hills"
    temperature = _layers(seed, _TEMPERATURE, place, 60)
    moisture = _layers(seed, _MOISTURE, place, 20)
    if temperature < 0.34:
        return "tundra"
    if moisture < 0.4 and temperature > 0.5:
        return "desert"
    if moisture > 0.62 and height < 0.52:
        return "swamp"
    return "forest" if moisture > 0.5 else "grassland"


def find_start(seed: int, terrain: str | None) -> Hex | None:
    """The hex nearest the origin with this terrain and land around it, if there is one."""
    wanted = GENTLE_TERRAIN if terrain is None else {terrain}
    for place in sorted(in_range((0, 0), START_RADIUS), key=lambda p: (distance((0, 0), p), p)):
        if terrain_at(seed, place) in wanted:
            land = sum(terrain_at(seed, near) != "water" for near in neighbours(place))
            if land >= 3:
                return place
    return None


# --- Realms ------------------------------------------------------------------


@dataclass(frozen=True)
class RealmInfo:
    name: str
    kind: str
    goal: str
    center: Hex


def _realm_center(seed: int, cell: Hex) -> tuple[float, float]:
    """Kept away from the edges of the cell, so that realms get similar sizes."""
    x, y = (0.2 + 0.6 * _fraction(seed, _REALM, axis, *cell) for axis in (0, 1))
    return (cell[0] + x) * REALM_SIZE, (cell[1] + y) * REALM_SIZE


def realm_at(seed: int, place: Hex) -> Hex | None:
    """The cell of the realm a hex belongs to, which is the one with the nearest centre.
    Nobody rules the water."""
    if terrain_at(seed, place) == "water":
        return None
    x, y = to_plane(place)
    cell_x, cell_y = math.floor(x / REALM_SIZE), math.floor(y / REALM_SIZE)

    def squared(cell: Hex) -> float:
        cx, cy = _realm_center(seed, cell)
        return (cx - x) ** 2 + (cy - y) ** 2

    cells = [(cell_x + dx, cell_y + dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1)]
    return min(cells, key=lambda cell: (squared(cell), cell))


def realm_info(seed: int, cell: Hex) -> RealmInfo:
    x, y = _realm_center(seed, cell)
    r = round(y / ROW_HEIGHT)
    values = [number(seed, _REALM, part, *cell) for part in (2, 3, 4, 5)]
    return RealmInfo(
        name=pick(TABLES["realm_starts"], values[0]) + pick(TABLES["realm_ends"], values[1]),
        kind=pick(TABLES["realm_kinds"], values[2]),
        goal=pick(TABLES["realm_goals"], values[3]),
        center=(round(x - r / 2), r),
    )


def base_tension(seed: int, a: Hex, b: Hex) -> int:
    """How two realms get along at first, from 1 (allies) to 9 (war)."""
    return 1 + number(seed, _RELATION, *min(a, b), *max(a, b)) % 9


# --- Places and weather ------------------------------------------------------


@dataclass(frozen=True)
class PlaceInfo:
    name: str
    kind: PlaceKind


def _town_name(value: int) -> str:
    return pick(TABLES["town_starts"], value) + pick(TABLES["town_ends"], value >> 16)


def home_at(seed: int, place: Hex) -> PlaceInfo:
    """The settlement where a campaign starts if the hex has no place of its own."""
    kind = "harbor" if terrain_at(seed, place) == "coast" else "village"
    return PlaceInfo(_town_name(number(seed, _PLACE, 9, *place)), kind)


def place_at(seed: int, place: Hex) -> PlaceInfo | None:
    """At most one place in each cell of hexes, and none on water."""
    cell = place[0] // PLACE_CELL, place[1] // PLACE_CELL
    value = number(seed, _PLACE, *cell)
    if value % 100 >= 60:
        return None
    spot = (value >> 8) % PLACE_CELL, (value >> 16) % PLACE_CELL
    if (place[0] % PLACE_CELL, place[1] % PLACE_CELL) != spot:
        return None
    terrain = terrain_at(seed, place)
    if terrain == "water":
        return None
    kind = pick(TABLES["places"][terrain], value >> 24)
    chosen = number(seed, _PLACE, 1, *place)
    if kind in SETTLEMENTS:
        return PlaceInfo(_town_name(chosen), kind)
    noun = pick(TABLES["nouns"][kind], chosen >> 16)
    return PlaceInfo(f"The {pick(TABLES['adjectives'], chosen)} {noun}", kind)


def weather_at(seed: int, place: Hex, day: int) -> str:
    """The same over a wide area, and new every day."""
    tables = TABLES["weather"]
    x, y = to_plane(place)
    area = math.floor(x / WEATHER_SIZE), math.floor(y / WEATHER_SIZE)
    options = tables.get(terrain_at(seed, place), tables["other"])
    return pick(options, number(seed, _WEATHER, day, *area))


# --- Travel ------------------------------------------------------------------


def hours_to_enter(seed: int, place: Hex, *, boat: bool = False) -> int | None:
    """None if the party cannot go there."""
    if not in_bounds(place):
        return None
    terrain = terrain_at(seed, place)
    if terrain == "water":
        return BOAT_HOURS if boat else None
    return TRAVEL_HOURS[terrain]


def find_route(seed: int, start: Hex, end: Hex, *, boat: bool = False) -> list[Hex] | None:
    """The fastest way, without the start. None if there is none, or it is too far to tell."""
    if start == end:
        return []
    if distance(start, end) > MAX_ROUTE_DISTANCE or hours_to_enter(seed, end, boat=boat) is None:
        return None
    # A*: no hex takes less time than this, so the estimate is never too high.
    cheapest = BOAT_HOURS if boat else min(TRAVEL_HOURS.values())
    best: dict[Hex, int] = {start: 0}
    came_from: dict[Hex, Hex] = {}
    queue = [(cheapest * distance(start, end), start)]
    done: set[Hex] = set()
    while queue and len(done) < MAX_ROUTE_STEPS:
        _, current = heapq.heappop(queue)
        if current == end:
            path = [current]
            while came_from[path[-1]] != start:
                path.append(came_from[path[-1]])
            return path[::-1]
        if current in done:
            continue
        done.add(current)
        for near in neighbours(current):
            hours = hours_to_enter(seed, near, boat=boat)
            if hours is None:
                continue
            total = best[current] + hours
            if near not in best or total < best[near]:
                best[near], came_from[near] = total, current
                heapq.heappush(queue, (total + cheapest * distance(near, end), near))
    return None
