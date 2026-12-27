"""The one place to ask what is on the map: terrain, places, realms, weather and routes.

Everything about a world goes through its atlas instead of its seed, so that the map, travel,
events and prompts can never disagree about it. No database or network access here;
world_service.read_atlas() makes the atlas of a campaign.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.services import world_generator as generator
from app.services.hexgrid import Hex
from app.services.world_generator import PlaceInfo, RealmInfo, Terrain


@dataclass(frozen=True)
class Atlas:
    seed: int

    @property
    def version(self) -> int:
        """Of the generator, as stored with the world."""
        return generator.GENERATOR_VERSION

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

    # --- Travel ---

    def hours_to_enter(self, place: Hex, *, boat: bool = False) -> int | None:
        """None if the party cannot go there."""
        return generator.hours_to_enter(self.seed, place, boat=boat)

    def find_route(self, start: Hex, end: Hex, *, boat: bool = False) -> list[Hex] | None:
        """The fastest way, without the start. None if there is none, or it is too far."""
        return generator.find_route(self.seed, start, end, boat=boat)
