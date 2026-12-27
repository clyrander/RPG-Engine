"""What a turn does to the world: travel, new places and the clock.

The Dungeon Master says where the party goes, and Python works out the way and the time.

Functions that write must run inside the caller's transaction().
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable

from app.schemas.state import StateChanges
from app.schemas.world import MAX_MINUTES, Clock, Landmark, Position
from app.schemas.world_changes import NewLandmark, Travel
from app.schemas.world_layout import LayoutPlace
from app.services import relationship_service, world_authored, world_service, world_ticks
from app.services.hexgrid import HEX_MILES, Hex, direction_to, in_bounds, walk
from app.services.names import name_key
from app.services.world_atlas import Atlas

# The party walks this long in a day and rests for the remainder.
WALKING_HOURS = 8
# How far one turn can bring the party, in hours on the road.
MAX_TRAVEL_HOURS = 80
# A turn without a reported time.
TURN_MINUTES = 10


def _bare(name: str) -> str:
    return name_key(name).removeprefix("the ")


def _named(landmarks: Iterable[Landmark], name: str) -> Landmark | None:
    """A place by its name, or else by that in the blueprint, with or without an article."""
    places, wanted = list(landmarks), _bare(name)
    return next(
        (
            item
            for field in ("name", "origin")
            for item in places
            # Most places have no origin, which must not match a name without visible characters.
            if wanted and _bare(getattr(item, field) or "") == wanted
        ),
        None,
    )


def _hidden(conn: sqlite3.Connection, atlas: Atlas, name: str) -> LayoutPlace | None:
    places = world_service.hidden_places(conn, atlas)
    return next((item for item in places if _bare(item.name) == _bare(name)), None)


def _discovered(names: Iterable[str]) -> list[str]:
    return [f"Discovered {name}" for name in names]


def _add_landmarks(
    conn: sqlite3.Connection, atlas: Atlas, items: Iterable[NewLandmark], here: Hex, *, ooc: bool
) -> list[str]:
    """Store new places seen from a hex. A name already in use keeps its place, and one of the
    author's hidden places appears where the author has it. Returns lines about those."""
    names = []
    for item in items:
        if hidden := _hidden(conn, atlas, item.name):
            # Out of character, the name can only be the player's own guess.
            if not ooc:
                names.append(world_service.reveal(conn, hidden, item.note))
            continue
        steps = walk(here, item.direction, item.distance) if item.direction else []
        place = steps[-1] if steps else here
        known = _named(world_service.read_landmarks(conn), item.name)
        if name_key(item.name) and in_bounds(place) and not known:
            world_service.add_landmark(
                conn, item.name, item.kind, place, note=item.note, source="dm"
            )
    return _discovered(names)


def _find_way(
    conn: sqlite3.Connection, atlas: Atlas, travel: Travel, here: Hex
) -> tuple[list[Hex], str | None]:
    """The hexes on the way, and why the party does not get further."""
    target = _named(world_service.read_landmarks(conn), travel.to) if travel.to else None
    if target is not None:
        end, name = (target.q, target.r), target.name
    elif travel.direction:
        # Straight on, as far as it goes.
        path: list[Hex] = []
        for place in walk(here, travel.direction, travel.distance):
            if atlas.hours_to_enter(place, boat=travel.boat) is None:
                return path, "Water blocks the way" if in_bounds(place) else "The world ends here"
            path.append(place)
        return path, None
    elif travel.has_hex:
        end, name = (travel.q, travel.r), "that place"
    else:
        return [], f"{travel.to} is not on the map, so the party stays where it is"
    route = atlas.find_route(here, end, boat=travel.boat)
    return (route, None) if route is not None else ([], f"The party finds no way to {name}")


def _shorten(atlas: Atlas, path: list[Hex], *, boat: bool) -> tuple[list[Hex], int]:
    """As much of the way as one turn allows, and the hours it takes."""
    hours = 0
    for index, place in enumerate(path):
        more = atlas.hours_to_enter(place, boat=boat)
        if hours + more > MAX_TRAVEL_HOURS:
            return path[:index], hours
        hours += more
    return path, hours


def _with_rests(hours: int) -> int:
    """Hours on the road and the nights between them."""
    return hours + max(0, hours - 1) // WALKING_HOURS * (24 - WALKING_HOURS)


def _travel(
    conn: sqlite3.Connection, atlas: Atlas, here: Hex, travel: Travel, turn_id: int, *, ooc: bool
) -> tuple[Hex, int, list[str]]:
    """Move the party. Returns where it is, the minutes it took and lines about it."""
    names = []
    if travel.to and not ooc and (hidden := _hidden(conn, atlas, travel.to)):
        names.append(world_service.reveal(conn, hidden))
    way, problem = _find_way(conn, atlas, travel, here)
    path, hours = _shorten(atlas, way, boat=travel.boat)
    if len(path) < len(way):
        problem = "The rest of the way is left for later"
    if not path:
        return here, 0, [*_discovered(names), *([problem] if problem else [])]
    end = path[-1]
    names += world_service.visit(conn, atlas, path, turn_id, came_from=None if ooc else here)
    world_service.write_position(conn, end)
    if not ooc:
        world_authored.roll_encounter(conn, atlas, end)
    hexes = "1 hex" if len(path) == 1 else f"{len(path)} hexes"
    note = (
        f"Travelled {hexes} {direction_to(here, end)} ({len(path) * HEX_MILES} miles), "
        f"{hours} hours on the way"
    )
    note = f"{note}. {problem}" if problem else note
    return end, _with_rests(hours) * 60, [note, *_discovered(names)]


def _is_ooc(conn: sqlite3.Connection, turn_id: int) -> bool:
    row = conn.execute("SELECT kind FROM turns WHERE id = ?", (turn_id,)).fetchone()
    return row is not None and row["kind"] == "ooc"


def _is_first_visit(conn: sqlite3.Connection, turn_id: int, place: Hex) -> bool:
    """Whether the party has come to a hex in this turn and never before."""
    query = "SELECT 1 FROM world_hexes WHERE q = ? AND r = ? AND turn_id = ?"
    return conn.execute(query, (*place, turn_id)).fetchone() is not None


def apply_changes(
    conn: sqlite3.Connection, turn_id: int, changes: StateChanges, seen: Position | None
) -> list[str]:
    """Apply one turn to the world and return lines telling the player what happened.

    seen is where the party was when the Dungeon Master was asked. If the player has moved
    it since, that move stands and the travel is dropped.
    """
    world = world_service.read_active(conn)
    if world is None:
        return []
    atlas, here = world_service.read_atlas(conn), (world.q, world.r)
    ooc = _is_ooc(conn, turn_id)
    travel, notes, minutes = changes.travel, [], 0
    if travel and seen is not None and (seen.q, seen.r) != here:
        travel = None
        notes.append("You moved the party meanwhile, so it stays where you put it")

    def is_destination(item: NewLandmark) -> bool:
        """Seen from where the party sets out, unless the way there is given instead."""
        if not travel or not travel.to or _bare(travel.to) != _bare(item.name):
            return False
        return item.direction is not None or not (travel.direction or travel.has_hex)

    first = [item for item in changes.new_landmarks if is_destination(item)]
    others = [item for item in changes.new_landmarks if item not in first]
    notes += _add_landmarks(conn, atlas, first, here, ooc=ooc)
    if travel:
        here, minutes, lines = _travel(conn, atlas, here, travel, turn_id, ooc=ooc)
        notes += lines
    notes += _add_landmarks(conn, atlas, others, here, ooc=ooc)

    # The reported time may include the travel, so the two are not added up.
    reported = TURN_MINUTES if changes.hours_passed is None else round(changes.hours_passed * 60)
    clock = Clock(
        minutes=min(world.minutes + max(minutes, reported), MAX_MINUTES),
        ticks=world.ticks,
        tick_turn=world.tick_turn,
    )
    world_service.write_clock(conn, clock)
    if _is_first_visit(conn, turn_id, here):
        world_authored.arrive(conn)
    number = relationship_service.number_of_turn(conn, turn_id)
    world_ticks.advance(conn, number, world.minutes)
    return notes
