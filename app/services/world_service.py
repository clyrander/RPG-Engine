"""The world as the party knows it: position, clock, landmarks, realms and rumors.

Terrain, weather and places nobody has found are calculated by world_generator and never
stored. Hexes are stored when visited, and their neighbours count as seen.

Functions that write must run inside the caller's transaction().
"""

from __future__ import annotations

import secrets
import sqlite3
from collections.abc import Collection, Iterable
from typing import Any

from app.errors import Conflict, NotFound
from app.schemas.world import (
    MAX_MINUTES,
    Attitude,
    Clock,
    HexOut,
    Landmark,
    LandmarkOut,
    MapOut,
    Position,
    Realm,
    RealmOut,
    Realms,
    Relation,
    RelationOut,
    Rumor,
    RumorOut,
    Source,
    World,
    WorldOut,
)
from app.services import relationship_service
from app.services import world_generator as generator
from app.services.hexgrid import Hex, direction_to, distance, in_bounds, in_range, neighbours
from app.services.names import name_key

DAY = 24 * 60
# The first day begins in the morning.
START_MINUTES = 8 * 60
# Places and realms this near are known from the start.
START_ZONE = 8
# Seeds tried for a start with the terrain the player wants.
MAX_SEEDS = 60
# Put before a name that is already in use.
NAME_WORDS = ("New", "Far", "Lesser", "Upper", "Lower")


# --- Reading -----------------------------------------------------------------


def read_world(conn: sqlite3.Connection) -> World | None:
    """The world's row, also while it is off. It can be missing in an imported database."""
    row = conn.execute("SELECT * FROM world WHERE id = 1").fetchone()
    return World(**dict(row)) if row else None


def read_active(conn: sqlite3.Connection) -> World | None:
    world = read_world(conn)
    return world if world and world.enabled else None


def _rows(conn: sqlite3.Connection, table: str) -> list[dict[str, Any]]:
    return [dict(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY id")]


def read_landmarks(conn: sqlite3.Connection) -> list[Landmark]:
    return [Landmark(**row) for row in _rows(conn, "world_landmarks")]


def read_realms(conn: sqlite3.Connection) -> Realms:
    relations = conn.execute("SELECT * FROM world_relations ORDER BY realm_a, realm_b")
    return Realms(realms=_rows(conn, "world_realms"), relations=[dict(row) for row in relations])


def read_rumors(conn: sqlite3.Connection) -> list[Rumor]:
    return [Rumor(**row) for row in _rows(conn, "world_events")]


def read_parts(conn: sqlite3.Connection) -> dict[str, Any]:
    """The world as fields of CampaignState. Empty while the world is off."""
    world = read_active(conn)
    if world is None:
        return {}
    return {
        "world_seed": world.seed,
        "position": Position(q=world.q, r=world.r),
        "clock": Clock(minutes=world.minutes, ticks=world.ticks, tick_turn=world.tick_turn),
        "landmarks": read_landmarks(conn),
        "realms": read_realms(conn),
        "rumors": read_rumors(conn),
    }


def check_all(conn: sqlite3.Connection) -> None:
    """Raise ValueError if an imported database holds an invalid world."""
    read_world(conn)
    read_rumors(conn)
    for item in (*read_landmarks(conn), *read_realms(conn).realms):
        # A wrong key would allow two places with the same name.
        if not item.name_key or item.name_key != name_key(item.name):
            raise ValueError("A place has the wrong name key")


# --- Writing -----------------------------------------------------------------


def _insert(
    conn: sqlite3.Connection, table: str, item: Landmark | Realm | Relation | Rumor
) -> int:
    """Store a row. An id of 0 lets SQLite pick the next one."""
    values = item.model_dump()
    if values.get("id") == 0:
        values["id"] = None
    columns = ", ".join(values)
    marks = ", ".join(f":{name}" for name in values)
    return conn.execute(f"INSERT INTO {table} ({columns}) VALUES ({marks})", values).lastrowid


def _replace(
    conn: sqlite3.Connection, table: str, items: Iterable[Landmark | Realm | Relation | Rumor]
) -> None:
    conn.execute(f"DELETE FROM {table}")
    for item in items:
        _insert(conn, table, item)


def write_position(conn: sqlite3.Connection, place: Hex) -> None:
    conn.execute("UPDATE world SET q = ?, r = ?", place)


def write_clock(conn: sqlite3.Connection, clock: Clock) -> None:
    conn.execute(
        "UPDATE world SET minutes = :minutes, ticks = :ticks, tick_turn = :tick_turn",
        clock.model_dump(),
    )


def restore(conn: sqlite3.Connection, parts: Collection[str], before: dict[str, Any]) -> None:
    """Put back these parts, as returned by read_parts()."""
    if "position" in parts:
        write_position(conn, (before["position"].q, before["position"].r))
    if "clock" in parts:
        write_clock(conn, before["clock"])
    if "landmarks" in parts:
        _replace(conn, "world_landmarks", before["landmarks"])
    if "realms" in parts:
        # Relations go with their realms.
        _replace(conn, "world_realms", before["realms"].realms)
        _replace(conn, "world_relations", before["realms"].relations)
    if "rumors" in parts:
        _replace(conn, "world_events", before["rumors"])


# --- Discovering -------------------------------------------------------------


def _free_name(conn: sqlite3.Connection, table: str, name: str) -> str:
    """The name, or a variation of it if it is in use."""
    taken = {row["name_key"] for row in conn.execute(f"SELECT name_key FROM {table}")}
    article, rest = ("The ", name[4:]) if name.startswith("The ") else ("", name)
    options = [name, *(f"{article}{word} {rest}" for word in NAME_WORDS)]
    for option in options:
        if name_key(option) not in taken:
            return option
    count = 2
    while name_key(f"{name} {count}") in taken:
        count += 1
    return f"{name} {count}"


def add_landmark(
    conn: sqlite3.Connection, name: str, kind: str, place: Hex, *, note: str = "", source: Source
) -> int:
    item = Landmark(
        id=0,
        name=name,
        name_key=name_key(name),
        kind=kind,
        q=place[0],
        r=place[1],
        note=note,
        source=source,
    )
    return _insert(conn, "world_landmarks", item)


def _find_places(conn: sqlite3.Connection, seed: int, area: Iterable[Hex]) -> None:
    known = {(item.q, item.r) for item in read_landmarks(conn) if item.source == "generated"}
    for place in dict.fromkeys(area):
        found = generator.place_at(seed, place)
        if found and place not in known:
            name = _free_name(conn, "world_landmarks", found.name)
            add_landmark(conn, name, found.kind, place, source="generated")


def _find_realms(conn: sqlite3.Connection, seed: int, area: Iterable[Hex]) -> None:
    """Store realms not heard of before, and how they get along with those beside them."""
    known = {(item.cell_x, item.cell_y): item.id for item in read_realms(conn).realms}
    for cell in dict.fromkeys(generator.realm_at(seed, place) for place in area):
        if cell is None or cell in known:
            continue
        info = generator.realm_info(seed, cell)
        name = _free_name(conn, "world_realms", info.name)
        realm = Realm(
            id=0,
            name=name,
            name_key=name_key(name),
            kind=info.kind,
            note=f"It {info.goal}.",
            cell_x=cell[0],
            cell_y=cell[1],
        )
        realm_id = _insert(conn, "world_realms", realm)
        for other, other_id in known.items():
            if max(abs(cell[0] - other[0]), abs(cell[1] - other[1])) == 1:
                relation = Relation(
                    realm_a=min(realm_id, other_id),
                    realm_b=max(realm_id, other_id),
                    tension=generator.base_tension(seed, cell, other),
                )
                _insert(conn, "world_relations", relation)
        known[cell] = realm_id


def visit(conn: sqlite3.Connection, seed: int, places: Iterable[Hex], turn_id: int | None) -> None:
    """Mark hexes as visited and find what is there and beside them.

    Undoing the turn that first visited a hex forgets it. Without a turn, the player moved
    the party, and the hex is kept.
    """
    seen: dict[Hex, None] = {}
    for place in places:
        conn.execute(
            """
            INSERT INTO world_hexes (q, r, turn_id) VALUES (:q, :r, :turn)
            ON CONFLICT (q, r) DO UPDATE SET turn_id = NULL WHERE :turn IS NULL
            """,
            {"q": place[0], "r": place[1], "turn": turn_id},
        )
        seen |= dict.fromkeys([place, *filter(in_bounds, neighbours(place))])
    _find_places(conn, seed, seen)
    _find_realms(conn, seed, seen)


# --- Setting up --------------------------------------------------------------


def _is_set_up(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM world_hexes LIMIT 1").fetchone() is not None


def _new_seed() -> int:
    return secrets.randbelow(generator.MAX_SEED + 1)


def set_up(conn: sqlite3.Connection, *, terrain: str | None = None, replace: bool = False) -> None:
    """Start a new world, with the party in a settlement and the area around it known."""
    old, was_set_up = read_world(conn), _is_set_up(conn)
    if was_set_up and not replace:
        raise Conflict("This campaign already has a world")
    # Not every world has every terrain near its origin.
    seed = _new_seed() if old is None or was_set_up else old.seed
    for _ in range(MAX_SEEDS):
        start = generator.find_start(seed, terrain)
        if start is not None:
            break
        seed = _new_seed()
    else:
        raise Conflict("No world with that starting terrain was found; try again")

    for table in ("world_hexes", "world_landmarks", "world_realms", "world_events", "world"):
        conn.execute(f"DELETE FROM {table}")
    conn.execute(
        """
        INSERT INTO world (id, seed, generator_version, enabled, q, r, minutes, tick_turn)
        VALUES (1, ?, ?, 1, ?, ?, ?, ?)
        """,
        (
            seed,
            generator.GENERATOR_VERSION,
            *start,
            START_MINUTES,
            relationship_service.turns_played(conn),
        ),
    )
    here = generator.place_at(seed, start)
    if here is None or here.kind not in generator.SETTLEMENTS:
        home = generator.home_at(seed, start)
        note = "Where the story began."
        add_landmark(conn, home.name, home.kind, start, note=note, source="player")
    # The realm of the start first, then outwards from there.
    zone = sorted(in_range(start, START_ZONE), key=lambda place: distance(start, place))
    _find_places(conn, seed, zone)
    _find_realms(conn, seed, zone)
    visit(conn, seed, [start], None)


def set_enabled(conn: sqlite3.Connection, enabled: bool) -> None:
    """Turning the world off keeps the map."""
    if enabled and not _is_set_up(conn):
        raise Conflict("Set up the world first")
    conn.execute("UPDATE world SET enabled = ?", (int(enabled),))


# NEXT PART
