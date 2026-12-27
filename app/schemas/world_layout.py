"""Where a blueprint's places ended up on the map, as kept in the campaign's database.

It has the names and places of what the party has not found, so the rules for the campaign
bible apply: never add it to a response model, a log or a prompt.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, Field

from app.schemas.blueprint import MAX_LOCATIONS
from app.schemas.common import Name
from app.schemas.world import Position
from app.services.world_generator import PlaceKind, Terrain

# Every place and the start, each with one hex of water and its neighbours.
MAX_PAINTED = (MAX_LOCATIONS + 1) * 8


class LayoutHex(Position):
    terrain: Terrain


class LayoutPlace(Position):
    name: Name
    kind: PlaceKind
    # Whether the players know of it from the start.
    known: bool


class LayoutRegion(Position):
    name: Name
    radius: Annotated[int, Field(ge=1, le=10)]
    # None leaves the land as the seed made it.
    terrain: Terrain | None
    # Whether it is a realm that the players can hear of. Older layouts do not say, and their
    # campaigns keep the realms they have.
    realm: bool = False


class Layout(BaseModel):
    start: Position
    places: Annotated[list[LayoutPlace], Field(max_length=MAX_LOCATIONS)]
    regions: Annotated[list[LayoutRegion], Field(max_length=MAX_LOCATIONS)]
    # Single hexes, which come before the regions.
    terrain: Annotated[list[LayoutHex], Field(max_length=MAX_PAINTED)]
