"""What the author of the campaign wrote about the world, as the party comes upon it: rumors, and
what happens on the way.

Python decides when, from the seed and what has happened, so that regenerating a turn is no way
to get another result. Hidden places are in world_service, as they are part of the map.

Functions that write must run inside the caller's transaction().
"""

from __future__ import annotations

import sqlite3

from app.schemas.blueprint import Blueprint, Location
from app.schemas.world import MAX_MINUTES, Landmark, Rumor
from app.services import bible_service, world_service
from app.services import world_generator as generator
from app.services.hexgrid import Hex, distance
from app.services.names import name_key
from app.services.world_atlas import AnchoredAtlas, Atlas

# Of 100 journeys, how many something happens on.
ENCOUNTER_CHANCE = 30
# How long people talk about the same thing.
RUMOR_DAYS = 10
# These keep the choices independent of each other and of those in world_ticks.
_RUMOR, _CHANCE, _ENCOUNTER = range(300, 303)


def _by_key(bible: Blueprint) -> dict[str, Location]:
    return {name_key(item.name): item for item in bible.locations}


def _with_parents(item: Location, by_key: dict[str, Location]) -> list[Location]:
    """A location and then what it is inside, the nearest first."""
    found = [item]
    while (parent := by_key.get(name_key(found[-1].parent))) and parent not in found:
        found.append(parent)
    return found


# --- Rumors ------------------------------------------------------------------


def hear(conn: sqlite3.Connection, place: Landmark, value: int, minutes: int) -> bool:
    """Let one of the author's rumors go around at a place, and return whether there was one.

    value chooses which. Those that people already talk about are left out.
    """
    bible = bible_service.read(conn) if place.origin else None
    by_key = _by_key(bible) if bible else {}
    item = by_key.get(name_key(place.origin or ""))
    if item is None:
        return False
    # The party has found the place itself, but may not know of everything around it.
    sources = [item, *(it for it in _with_parents(item, by_key)[1:] if it.known)]
    told = {rumor.text for rumor in world_service.read_rumors(conn)}
    fresh = [it.text for source in sources for it in source.rumors if it.text not in told]
    if not fresh:
        return False
    rumor = Rumor(
        id=0,
        kind="local",
        text=generator.pick(fresh, value),
        q=place.q,
        r=place.r,
        minutes=minutes,
        expires=min(minutes + RUMOR_DAYS * world_service.DAY, MAX_MINUTES),
    )
    world_service.insert_rumor(conn, rumor)
    return True


def arrive(conn: sqlite3.Connection) -> None:
    """Let the party hear what people say where it has come for the first time."""
    world = world_service.read_active(conn)
    if world is None:
        return
    here = world.q, world.r
    value = generator.number(world.seed, _RUMOR, *here)
    for place in world_service.read_landmarks(conn):
        if (place.q, place.r) == here and hear(conn, place, value, world.minutes):
            return


# --- Encounters --------------------------------------------------------------


def _locations_at(conn: sqlite3.Connection, atlas: AnchoredAtlas, here: Hex) -> list[Location]:
    """The author's places that the party has found in a hex, what they are inside, and the
    regions around it."""
    bible = bible_service.read(conn)
    if bible is None:
        return []
    by_key = _by_key(bible)
    origins = [
        item.origin
        for item in world_service.read_landmarks(conn)
        if item.origin and (item.q, item.r) == here
    ]
    found: dict[str, Location] = {}
    for origin in origins:
        if item := by_key.get(name_key(origin)):
            found |= {name_key(it.name): it for it in _with_parents(item, by_key)}
    for region in atlas.layout.regions:
        key = name_key(region.name)
        if distance((region.q, region.r), here) <= region.radius and key in by_key:
            found[key] = by_key[key]
    return list(found.values())


def roll_encounter(conn: sqlite3.Connection, atlas: Atlas, here: Hex) -> None:
    """Decide what the party meets at the end of a journey. The Dungeon Master is told in the
    next turn, as the story of this one is already written."""
    if not isinstance(atlas, AnchoredAtlas):
        return
    journeys = world_service.read_journeys(conn)
    count, waiting = journeys.count + 1, journeys.waiting
    if generator.number(atlas.seed, _CHANCE, count) % 100 < ENCOUNTER_CHANCE:
        options = [it for place in _locations_at(conn, atlas, here) for it in place.encounters]
        # Each as many times as it weighs, which is at most 100.
        weighted = [it.text for it in options for _ in range(it.weight)]
        if weighted:
            waiting = generator.pick(weighted, generator.number(atlas.seed, _ENCOUNTER, count))
    changed = journeys.model_copy(update={"count": count, "waiting": waiting})
    world_service.write_journeys(conn, changed)


def finish_encounter(conn: sqlite3.Connection) -> None:
    """The Dungeon Master has been told of the one that was waiting."""
    journeys = world_service.read_journeys(conn)
    if journeys.waiting is not None:
        world_service.write_journeys(conn, journeys.model_copy(update={"waiting": None}))
