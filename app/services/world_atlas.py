"""The one place to ask what is on the map: terrain, places, realms, weather and routes.

Everything about a world goes through its atlas instead of its seed, so that the map, travel,
events and prompts can never disagree about it. No database or network access here;
world_service.read_atlas() makes the atlas of a campaign.
"""

from __future__ import annotations

import heapq
import math
from dataclasses import dataclass
from functools import cached_property

from app.schemas.world_layout import Layout, LayoutRegion
from app.services import world_generator as generator
from app.services.hexgrid import (
    MAX_COORDINATE,
    Hex,
    distance,
    in_bounds,
    neighbours,
    to_plane,
)
from app.services.world_generator import PlaceInfo, RealmInfo, Terrain

ANCHORED_VERSION = 2
# The first number of the cells of the author's regions, and the second is their place in the
# layout. The cells of generated realms never get this far from the origin.
AUTHORED_CELL = MAX_COORDINATE
# Keeps the weather independent of other uses of the same numbers.
_WEATHER = 200


@dataclass(frozen=True)
class Atlas:
    """A world that is only made from its seed."""

    seed: int

    @property
    def version(self) -> int:
        """Of the generator, as stored with the world."""
        return generator.GENERATOR_VERSION

    @property
    def place_names(self) -> list[str]:
        """Those that nothing generated may have. They can be secret."""
        return []

    @property
    def realm_names(self) -> list[str]:
        return []

    # --- Terrain and weather ---

    def terrain_at(self, place: Hex) -> Terrain:
        return generator.terrain_at(self.seed, place)

    def find_start(self, terrain: str | None) -> Hex | None:
        """Where a campaign can start, if this world has such a place."""
        return generator.find_start(self.seed, terrain)

    def weather_at(self, place: Hex, day: int) -> str:
        return generator.weather_at(self.seed, place, day)

    # --- Places and realms ---

    def place_at(self, place: Hex) -> PlaceInfo | None:
        return generator.place_at(self.seed, place)

    def home_at(self, place: Hex) -> PlaceInfo:
        """The settlement for a start without a place of its own."""
        return generator.home_at(self.seed, place)

    def realm_at(self, place: Hex) -> Hex | None:
        """The cell of the realm a hex belongs to. Nobody rules the water."""
        return generator.realm_at(self.seed, place)

    def realm_info(self, cell: Hex) -> RealmInfo:
        return generator.realm_info(self.seed, cell)

    def base_tension(self, a: Hex, b: Hex) -> int:
        """How the realms of two cells get along at first."""
        return generator.base_tension(self.seed, a, b)

    def are_neighbours(self, a: Hex, b: Hex) -> bool:
        """Whether the realms of two cells have anything to do with each other."""
        return max(abs(a[0] - b[0]), abs(a[1] - b[1])) == 1

    # --- Travel ---

    def hours_to_enter(self, place: Hex, *, boat: bool = False) -> int | None:
        """None if the party cannot go there."""
        return generator.hours_to_enter(self.seed, place, boat=boat)

    def find_route(self, start: Hex, end: Hex, *, boat: bool = False) -> list[Hex] | None:
        """The fastest way, without the start. None if there is none, or it is too far."""
        return generator.find_route(self.seed, start, end, boat=boat)


@dataclass(frozen=True)
class AnchoredAtlas(Atlas):
    """A world with places and regions from a blueprint, on land from the seed.

    Changing any result here redraws the maps of existing campaigns, as in world_generator.
    The functions there look at the seed's own terrain, so those that depend on it are made
    again here.
    """

    layout: Layout

    @property
    def version(self) -> int:
        return ANCHORED_VERSION

    @property
    def place_names(self) -> list[str]:
        return [item.name for item in self.layout.places]

    @property
    def realm_names(self) -> list[str]:
        return [item.name for item in self.layout.regions if item.realm]

    # --- Terrain and weather ---

    @cached_property
    def _painted(self) -> dict[Hex, Terrain]:
        return {(item.q, item.r): item.terrain for item in self.layout.terrain}

    @cached_property
    def _regions(self) -> list[LayoutRegion]:
        """Those with a terrain. The smallest comes first, as it can lie inside another."""
        return sorted((i for i in self.layout.regions if i.terrain), key=lambda i: i.radius)

    @cached_property
    def _known_terrain(self) -> dict[Hex, Terrain]:
        """What has been worked out already, as a route asks for the same hexes many times."""
        return {}

    def region_at(self, place: Hex) -> LayoutRegion | None:
        """The region that decides the terrain of a hex."""
        covers = (i for i in self._regions if distance((i.q, i.r), place) <= i.radius)
        return next(covers, None)

    def _find_terrain(self, place: Hex) -> Terrain:
        if place in self._painted:
            return self._painted[place]
        terrain = generator.terrain_at(self.seed, place)
        region = self.region_at(place)
        # A coast needs its sea.
        if region is None or (region.terrain == "coast" and terrain == "water"):
            return terrain
        return region.terrain

    def terrain_at(self, place: Hex) -> Terrain:
        if place not in self._known_terrain:
            self._known_terrain[place] = self._find_terrain(place)
        return self._known_terrain[place]

    def find_start(self, terrain: str | None) -> Hex:
        """Where the layout has it, as everything else was measured from there."""
        return self.layout.start.q, self.layout.start.r

    def weather_at(self, place: Hex, day: int) -> str:
        tables = generator.TABLES["weather"]
        x, y = to_plane(place)
        size = generator.WEATHER_SIZE
        area = math.floor(x / size), math.floor(y / size)
        options = tables.get(self.terrain_at(place), tables["other"])
        return generator.pick(options, generator.number(self.seed, _WEATHER, day, *area))

    # --- Places and realms ---

    @cached_property
    def _taken(self) -> set[Hex]:
        return {(item.q, item.r) for item in self.layout.places}

    def place_at(self, place: Hex) -> PlaceInfo | None:
        """What the seed has there, without what does not fit the land. The author's own
        places are in the layout, and nothing else is put where they are."""
        if place in self._taken:
            return None
        found = generator.place_at(self.seed, place)
        terrain = self.terrain_at(place)
        if found is None or terrain == generator.terrain_at(self.seed, place):
            return found
        return found if found.kind in generator.TABLES["places"].get(terrain, ()) else None

    def home_at(self, place: Hex) -> PlaceInfo:
        kind = "harbor" if self.terrain_at(place) == "coast" else "village"
        return PlaceInfo(generator.home_at(self.seed, place).name, kind)

    @cached_property
    def _realms(self) -> list[tuple[Hex, LayoutRegion]]:
        """The author's regions that are realms, by their cells. The smallest comes first."""
        cells = (
            ((AUTHORED_CELL, number), item)
            for number, item in enumerate(self.layout.regions)
            if item.realm
        )
        return sorted(cells, key=lambda pair: pair[1].radius)

    def realm_info(self, cell: Hex) -> RealmInfo:
        # An imported snapshot can have any cell.
        if cell[0] != AUTHORED_CELL or not 0 <= cell[1] < len(self.layout.regions):
            return super().realm_info(cell)
        region = self.layout.regions[cell[1]]
        # What it wants is for the author to say.
        return RealmInfo(region.name, "region", "", (region.q, region.r))

    def are_neighbours(self, a: Hex, b: Hex) -> bool:
        # An invented war could contradict the author's story.
        return AUTHORED_CELL not in (a[0], b[0]) and super().are_neighbours(a, b)

    def realm_at(self, place: Hex) -> Hex | None:
        if self.terrain_at(place) == "water":
            return None
        for authored, region in self._realms:
            if distance((region.q, region.r), place) <= region.radius:
                return authored
        cell = generator.realm_at(self.seed, place)
        if cell is not None:
            return cell
        # Water in the seed's own world, which belongs to nobody there.
        x, y = to_plane(place)
        size = generator.REALM_SIZE
        cell_x, cell_y = math.floor(x / size), math.floor(y / size)
        cells = [(cell_x + dx, cell_y + dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1)]
        return min(cells, key=lambda item: (distance(place, self.realm_info(item).center), item))

    # --- Travel ---

    def hours_to_enter(self, place: Hex, *, boat: bool = False) -> int | None:
        if not in_bounds(place):
            return None
        terrain = self.terrain_at(place)
        if terrain == "water":
            return generator.BOAT_HOURS if boat else None
        return generator.TRAVEL_HOURS[terrain]

    def find_route(self, start: Hex, end: Hex, *, boat: bool = False) -> list[Hex] | None:
        if start == end:
            return []
        is_far = distance(start, end) > generator.MAX_ROUTE_DISTANCE
        if is_far or self.hours_to_enter(end, boat=boat) is None:
            return None
        # A*, as in world_generator.
        cheapest = generator.BOAT_HOURS if boat else min(generator.TRAVEL_HOURS.values())
        best: dict[Hex, int] = {start: 0}
        came_from: dict[Hex, Hex] = {}
        queue = [(cheapest * distance(start, end), start)]
        done: set[Hex] = set()
        while queue and len(done) < generator.MAX_ROUTE_STEPS:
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
                hours = self.hours_to_enter(near, boat=boat)
                if hours is None:
                    continue
                total = best[current] + hours
                if near not in best or total < best[near]:
                    best[near], came_from[near] = total, current
                    heapq.heappush(queue, (total + cheapest * distance(near, end), near))
        return None
