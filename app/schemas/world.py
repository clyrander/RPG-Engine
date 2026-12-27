"""The world: as stored, as edited by the player and as shown on the map.

Imported campaigns and snapshots are untrusted, so everything read from a database goes
through these models.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints

from app.schemas.common import Name, Note, StrictModel
from app.services.hexgrid import MAX_COORDINATE
from app.services.world_generator import MAX_SEED, PlaceKind, Terrain

MAX_MINUTES = 10**12
MAX_VIEW_RADIUS = 20

Coordinate = Annotated[int, Field(ge=-MAX_COORDINATE, le=MAX_COORDINATE)]
Minutes = Annotated[int, Field(ge=0, le=MAX_MINUTES)]
Counter = Annotated[int, Field(ge=0, le=2**53)]
Seed = Annotated[int, Field(ge=0, le=MAX_SEED)]
Tension = Annotated[int, Field(ge=0, le=10)]
StartTerrain = Literal[
    "coast", "grassland", "forest", "hills", "mountains", "swamp", "desert", "tundra"
]
Source = Literal["generated", "dm", "player"]
# The last one is by the author of the campaign.
RumorKind = Literal["conflict", "diplomacy", "trade", "trouble", "omen", "local"]
Attitude = Literal["Allied", "Friendly", "Wary", "Hostile", "At war"]


# --- Stored ------------------------------------------------------------------


class Position(BaseModel):
    q: Coordinate
    r: Coordinate


class Clock(BaseModel):
    """In-game minutes since midnight before the first day, and how far the world has
    moved on by itself."""

    minutes: Minutes
    ticks: Counter
    # Completed turns when the last tick was made.
    tick_turn: Counter


class Landmark(BaseModel):
    id: int
    name: Name
    name_key: str
    kind: PlaceKind
    q: Coordinate
    r: Coordinate
    note: Note
    source: Source
    # The name in the blueprint, or an empty text for a place that is not the author's. None
    # only in snapshots made before migration v17, until they are loaded.
    origin: Annotated[str, StringConstraints(max_length=120)] | None = None


class Realm(BaseModel):
    id: int
    name: Name
    name_key: str
    kind: Name
    note: Note
    # Where the generator placed it, which decides the hexes that belong to it.
    cell_x: Coordinate
    cell_y: Coordinate


class Relation(BaseModel):
    realm_a: int
    realm_b: int
    tension: Tension


class Realms(BaseModel):
    """The realms heard of and how they get along."""

    realms: list[Realm]
    relations: list[Relation]


class Rumor(BaseModel):
    id: int
    kind: RumorKind
    text: Annotated[str, StringConstraints(min_length=1, max_length=500)]
    q: Coordinate
    r: Coordinate
    minutes: Minutes
    expires: Minutes


class Journeys(BaseModel):
    """How many journeys the party has made, and what waits to happen after the latest one.

    Secret: never add it to a response model or a log.
    """

    count: Counter = 0
    waiting: Annotated[str, StringConstraints(min_length=1, max_length=500)] | None = None


class World(BaseModel):
    """The one row of the world table."""

    seed: Seed
    # 2 has a layout from a blueprint beside it.
    generator_version: Literal[1, 2]
    enabled: bool
    q: Coordinate
    r: Coordinate
    minutes: Minutes
    ticks: Counter
    tick_turn: Counter


# --- Requests ----------------------------------------------------------------


class WorldSetup(StrictModel):
    # None lets the app choose somewhere gentle.
    terrain: StartTerrain | None = None
    # Consent to losing the map of a world that is already set up.
    replace: bool = False


class WorldUpdate(StrictModel):
    enabled: bool


class PositionUpdate(StrictModel):
    q: Coordinate
    r: Coordinate


class LandmarkCreate(StrictModel):
    name: Name
    kind: PlaceKind = "other"
    q: Coordinate
    r: Coordinate
    note: Note = ""


class LandmarkUpdate(StrictModel):
    """Partial update; read with exclude_unset, so the defaults are never stored."""

    name: Name = ""
    kind: PlaceKind = "other"
    note: Note = ""


class RealmUpdate(StrictModel):
    """Partial update; read with exclude_unset, so the defaults are never stored."""

    name: Name = ""
    note: Note = ""


# --- Responses ---------------------------------------------------------------


class HexOut(BaseModel):
    q: int
    r: int
    terrain: Terrain
    # False for a hex only seen from the next one.
    visited: bool
    realm_id: int | None


class LandmarkOut(BaseModel):
    id: int
    name: str
    kind: PlaceKind
    q: int
    r: int
    note: str
    # Generated places cannot be deleted, as the party would only find them again.
    source: Source
    # From the party, in hexes. No direction means the party is there.
    distance: int
    direction: str | None


class RelationOut(BaseModel):
    name: str
    attitude: Attitude


class RealmOut(BaseModel):
    id: int
    name: str
    kind: str
    note: str
    relations: list[RelationOut]


class RumorOut(BaseModel):
    id: int
    kind: RumorKind
    text: str
    q: int
    r: int
    days_ago: int
    distance: int
    direction: str | None


class MapOut(BaseModel):
    """What the party knows of the world. Only hexes near the centre are included."""

    seed: int
    position: Position
    center: Position
    time: str
    weather: str
    terrain: Terrain
    realm_id: int | None
    hexes: list[HexOut]
    landmarks: list[LandmarkOut]
    realms: list[RealmOut]
    rumors: list[RumorOut]


class WorldOut(BaseModel):
    enabled: bool
    # There is a map, which may be turned off for now.
    is_set_up: bool
    # None while the world is off.
    map: MapOut | None


class PreviewHex(BaseModel):
    q: int
    r: int
    terrain: Terrain


class WorldPreview(BaseModel):
    """The land around the start of a world that has not been made."""

    seed: int
    position: Position
    terrain: Terrain
    hexes: list[PreviewHex]
