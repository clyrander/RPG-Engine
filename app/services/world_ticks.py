"""The world moving on by itself: how realms get along, and what people talk about.

A tick is made for each new day in the game, or after a number of turns without one. It
depends only on the seed, its number and what is known, so regenerating a turn is no way to
get other events.

Functions that write must run inside the caller's transaction().
"""

from __future__ import annotations

import sqlite3

from app.schemas.world import MAX_MINUTES, Clock, Landmark, Realm, Relation, Rumor, World
from app.services import world_generator as generator
from app.services import world_authored, world_service
from app.services.hexgrid import MAX_COORDINATE, Hex, distance
from app.services.world_atlas import Atlas
from app.services.world_service import DAY

# Turns without a new day before the world moves on anyway.
TICK_TURNS = 15
# After a long journey only the last days are worked out.
MAX_TICKS = 7
RUMORS_KEPT = 30
# Rumors are about realms and places this near.
NEWS_RADIUS = 30
# These keep the choices of a tick independent.
_RELATION, _CHANGE, _EVENT, _TEXT, _PLACE, _AMOUNT, _AUTHORED = range(100, 107)
TEXTS = generator.TABLES["events"]


def _limit(value: int, limit: int) -> int:
    return max(-limit, min(value, limit))


def _center(realm: Realm, atlas: Atlas) -> Hex:
    q, r = atlas.realm_info((realm.cell_x, realm.cell_y)).center
    return _limit(q, MAX_COORDINATE), _limit(r, MAX_COORDINATE)


def _border(a: Hex, b: Hex) -> Hex:
    return (a[0] + b[0]) // 2, (a[1] + b[1]) // 2


def _add_rumor(
    conn: sqlite3.Connection, kind: str, text: str, place: Hex, minutes: int, days: int
) -> None:
    rumor = Rumor(
        id=0,
        kind=kind,
        text=text,
        q=place[0],
        r=place[1],
        minutes=minutes,
        expires=min(minutes + days * DAY, MAX_MINUTES),
    )
    world_service.insert_rumor(conn, rumor)


def _move_relation(conn: sqlite3.Connection, world: World, tick: int, minutes: int) -> bool:
    """Change how two realms get along, and spread the word. Whether anything happened."""
    stored = world_service.read_realms(conn)
    realms = {realm.id: realm for realm in stored.realms}
    atlas, here = world_service.read_atlas(conn), (world.q, world.r)

    def border(item: Relation) -> Hex:
        a, b = realms[item.realm_a], realms[item.realm_b]
        return _border(_center(a, atlas), _center(b, atlas))

    near = [item for item in stored.relations if distance(here, border(item)) <= NEWS_RADIUS]
    if not near:
        return False
    chosen = generator.pick(near, generator.number(world.seed, _RELATION, tick))
    roll = generator.number(world.seed, _CHANGE, tick) % 100
    # Tension drifts back from the extremes, so neither war nor peace lasts forever.
    change = 1 if roll < 55 - (chosen.tension - 5) * 6 else -1
    tension = max(0, min(chosen.tension + change, 10))
    if tension == chosen.tension:
        return False
    conn.execute(
        "UPDATE world_relations SET tension = ? WHERE realm_a = ? AND realm_b = ?",
        (tension, chosen.realm_a, chosen.realm_b),
    )
    before, after = (world_service.attitude(value) for value in (chosen.tension, tension))
    if before != after:
        group = {"At war": "war", "Allied": "alliance"}.get(after)
        if group is None:
            group = "truce" if before == "At war" else "worse" if change > 0 else "better"
    elif tension >= 7:
        group = "skirmish"
    else:
        return False
    text = generator.pick(TEXTS[group], generator.number(world.seed, _TEXT, tick))
    a, b = realms[chosen.realm_a].name, realms[chosen.realm_b].name
    kind = "conflict" if group in ("war", "worse", "skirmish") else "diplomacy"
    _add_rumor(conn, kind, text.format(a=a, b=b), border(chosen), minutes, 10)
    return True


def _local_event(conn: sqlite3.Connection, world: World, tick: int, minutes: int) -> None:
    """Trade, trouble or an omen at a place nearby."""
    here = (world.q, world.r)

    def is_near(item: Landmark) -> bool:
        return distance(here, (item.q, item.r)) <= NEWS_RADIUS

    places = [item for item in world_service.read_landmarks(conn) if is_near(item)]
    if not places:
        return
    place = generator.pick(places, generator.number(world.seed, _PLACE, tick))
    value = generator.number(world.seed, _AUTHORED, tick)
    # Half of what is said at the author's places is by the author, if there is something left.
    if value % 2 == 0 and world_authored.hear(conn, place, value >> 1, minutes):
        return
    peopled = place.kind in generator.SETTLEMENTS
    kinds = ("trade", "trade", "trouble", "omen") if peopled else ("trouble", "omen")
    kind = generator.pick(kinds, generator.number(world.seed, _EVENT, tick))
    text = generator.pick(TEXTS[kind], generator.number(world.seed, _TEXT, tick, 1))
    where = (place.q, place.r)
    _add_rumor(conn, kind, text.format(place=place.name), where, minutes, 6)


def _tick(conn: sqlite3.Connection, world: World, tick: int, minutes: int) -> None:
    moved = _move_relation(conn, world, tick, minutes)
    if not moved or generator.number(world.seed, _AMOUNT, tick) % 3 == 0:
        _local_event(conn, world, tick, minutes)


def advance(conn: sqlite3.Connection, turn_number: int, minutes_before: int) -> int:
    """Make the ticks that are due after a turn, and return how many."""
    world = world_service.read_active(conn)
    if world is None:
        return 0
    days = world.minutes // DAY - minutes_before // DAY
    due = days or int(turn_number - world.tick_turn >= TICK_TURNS)
    if due <= 0:
        return 0
    for index in range(max(0, due - MAX_TICKS), due):
        # Each at the start of its day, and the last one now.
        minutes = world.minutes - (due - 1 - index) * DAY
        _tick(conn, world, world.ticks + index + 1, max(0, minutes))
    conn.execute(
        """
        DELETE FROM world_events WHERE expires <= ? OR id NOT IN (
            SELECT id FROM world_events ORDER BY id DESC LIMIT ?
        )
        """,
        (world.minutes, RUMORS_KEPT),
    )
    clock = Clock(minutes=world.minutes, ticks=world.ticks + due, tick_turn=turn_number)
    world_service.write_clock(conn, clock)
    return due
