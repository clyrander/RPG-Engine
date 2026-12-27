"""The world as the party knows it: position, clock, landmarks, realms and rumors.

Terrain, weather and places nobody has found are calculated by world_atlas and never
stored. Hexes are stored when visited, and their neighbours count as seen.

Functions that write must run inside the caller's transaction().
"""

from __future__ import annotations

import secrets
import sqlite3
from collections.abc import Collection, Iterable
from typing import Any

from app.errors import Conflict, Forbidden, NotFound
from app.schemas.blueprint import Blueprint, BlueprintMap, MapPlace
from app.schemas.world import (
    MAX_VIEW_RADIUS,
    Attitude,
    Clock,
    HexOut,
    Journeys,
    Landmark,
    LandmarkOut,
    MapOut,
    Position,
    PreviewHex,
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
    WorldPreview,
)
from app.schemas.world_layout import Layout, LayoutPlace
from app.services import relationship_service, world_layout
from app.services import world_generator as generator
from app.services.hexgrid import Hex, direction_to, distance, in_bounds, in_range, neighbours
from app.services.names import name_key
from app.services.world_atlas import ANCHORED_VERSION, AnchoredAtlas, Atlas

# In campaign_meta. It never changes during play, so it is not in the snapshots.
LAYOUT_KEY = "world_layout"
DAY = 24 * 60
# The first day begins in the morning.
START_MINUTES = 8 * 60
# Places and realms this near are known from the start.
START_ZONE = 8
# Seeds tried for a start with the terrain the player wants.
MAX_SEEDS = 60
PREVIEW_RADIUS = 5
# As far as it grows to show the author's places.
MAX_PREVIEW_RADIUS = 12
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


def _read_layout(conn: sqlite3.Connection) -> Layout | None:
    row = conn.execute(
        "SELECT value FROM campaign_meta WHERE key = ?", (LAYOUT_KEY,)
    ).fetchone()
    return Layout.model_validate_json(row["value"]) if row else None


def read_atlas(conn: sqlite3.Connection) -> Atlas | None:
    """What is on the map, also while the world is off. None if the world's row is missing."""
    world = read_world(conn)
    if world is None:
        return None
    if world.generator_version != ANCHORED_VERSION:
        return Atlas(world.seed)
    layout = _read_layout(conn)
    if layout is None:
        # Without it, the map would silently turn into another one.
        raise ValueError("The layout of the world is missing")
    return AnchoredAtlas(world.seed, layout)


def _rows(conn: sqlite3.Connection, table: str) -> list[dict[str, Any]]:
    return [dict(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY id")]


def read_landmarks(conn: sqlite3.Connection) -> list[Landmark]:
    return [Landmark(**row) for row in _rows(conn, "world_landmarks")]


def read_realms(conn: sqlite3.Connection) -> Realms:
    relations = conn.execute("SELECT * FROM world_relations ORDER BY realm_a, realm_b")
    return Realms(realms=_rows(conn, "world_realms"), relations=[dict(row) for row in relations])


def read_rumors(conn: sqlite3.Connection) -> list[Rumor]:
    return [Rumor(**row) for row in _rows(conn, "world_events")]


def read_journeys(conn: sqlite3.Connection) -> Journeys:
    row = conn.execute("SELECT data FROM world_journeys WHERE id = 1").fetchone()
    return Journeys.model_validate_json(row["data"]) if row else Journeys()


def place_keys(landmarks: Iterable[Landmark] | None) -> set[str]:
    """The keys of the places on the map, also under the names they have in the blueprint."""
    names = (name for item in landmarks or () for name in (item.name, item.origin))
    return {name_key(name) for name in names if name}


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
        "journeys": read_journeys(conn),
    }


def check_all(conn: sqlite3.Connection) -> None:
    """Raise ValueError if an imported database holds an invalid world."""
    is_anchored = isinstance(read_atlas(conn), AnchoredAtlas)
    if not is_anchored and _read_layout(conn) is not None:
        raise ValueError("There is a layout for another world")
    read_rumors(conn)
    read_journeys(conn)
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


def write_journeys(conn: sqlite3.Connection, journeys: Journeys) -> None:
    conn.execute(
        """
        INSERT INTO world_journeys (id, data) VALUES (1, ?)
        ON CONFLICT (id) DO UPDATE SET data = excluded.data
        """,
        (journeys.model_dump_json(),),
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
    if "journeys" in parts:
        write_journeys(conn, before["journeys"])


def insert_rumor(conn: sqlite3.Connection, rumor: Rumor) -> None:
    _insert(conn, "world_events", rumor)


# --- Discovering -------------------------------------------------------------


def _free_name(
    conn: sqlite3.Connection, table: str, name: str, reserved: Iterable[str] = ()
) -> str:
    """The name, or a variation of it if it is in use or reserved for something else."""
    taken = {row["name_key"] for row in conn.execute(f"SELECT name_key FROM {table}")}
    taken.update(map(name_key, reserved))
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
    conn: sqlite3.Connection,
    name: str,
    kind: str,
    place: Hex,
    *,
    note: str = "",
    source: Source,
    origin: str = "",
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
        origin=origin,
    )
    return _insert(conn, "world_landmarks", item)


def _least_used(options: list[str], first: str, texts: Collection[str]) -> str:
    """The option in the fewest texts. The generator's own choice wins a tie, and then
    those after it in the list, so the same world always gets the same answer."""
    start = options.index(first)
    ordered = options[start:] + options[:start]
    return min(ordered, key=lambda option: sum(option in text for text in texts))


def _find_places(conn: sqlite3.Connection, atlas: Atlas, area: Iterable[Hex]) -> None:
    landmarks = read_landmarks(conn)
    known = {(item.q, item.r) for item in landmarks if item.source == "generated"}
    names = [item.name for item in landmarks]
    for place in dict.fromkeys(area):
        found = atlas.place_at(place)
        if found and place not in known:
            name = found.name
            if found.kind not in generator.SETTLEMENTS:
                # "The Howling Halls": no adjective returns until all have been used.
                _, adjective, noun = name.split()
                adjective = _least_used(generator.TABLES["adjectives"], adjective, names)
                name = f"The {adjective} {noun}"
            name = _free_name(conn, "world_landmarks", name, atlas.place_names)
            add_landmark(conn, name, found.kind, place, source="generated")
            names.append(name)


def _find_realms(conn: sqlite3.Connection, atlas: Atlas, area: Iterable[Hex]) -> None:
    """Store realms not heard of before, and how they get along with those beside them."""
    realms = read_realms(conn).realms
    known = {(item.cell_x, item.cell_y): item.id for item in realms}
    notes = [item.note for item in realms]
    for cell in dict.fromkeys(atlas.realm_at(place) for place in area):
        if cell is None or cell in known:
            continue
        info = atlas.realm_info(cell)
        note, name = "", info.name
        # One of the author's regions has no goal, and keeps its name.
        if info.goal:
            # No goal returns until all have been used.
            note = f"It {_least_used(generator.TABLES['realm_goals'], info.goal, notes)}."
            notes.append(note)
            name = _free_name(conn, "world_realms", name, atlas.realm_names)
        else:
            # Unless the player has given it to another realm.
            name = _free_name(conn, "world_realms", name)
        realm = Realm(
            id=0,
            name=name,
            name_key=name_key(name),
            kind=info.kind,
            note=note,
            cell_x=cell[0],
            cell_y=cell[1],
        )
        realm_id = _insert(conn, "world_realms", realm)
        for other, other_id in known.items():
            if atlas.are_neighbours(cell, other):
                relation = Relation(
                    realm_a=min(realm_id, other_id),
                    realm_b=max(realm_id, other_id),
                    tension=atlas.base_tension(cell, other),
                )
                _insert(conn, "world_relations", relation)
        known[cell] = realm_id


def hidden_places(conn: sqlite3.Connection, atlas: Atlas) -> list[LayoutPlace]:
    """The author's places that the party has not found. Never tell the player."""
    if not isinstance(atlas, AnchoredAtlas):
        return []
    found = {name_key(item.origin) for item in read_landmarks(conn) if item.origin}
    return [
        item for item in atlas.layout.places if not item.known and name_key(item.name) not in found
    ]


def reveal(conn: sqlite3.Connection, place: LayoutPlace, note: str = "") -> str:
    """Put a hidden place on the map where the author has it, and return its name there."""
    key = name_key(place.name)
    for item in read_landmarks(conn):
        if item.name_key == key and item.source != "generated":
            # Somebody guessed the name, but only the author knows where it is.
            conn.execute(
                """
                UPDATE world_landmarks SET kind = ?, q = ?, r = ?, source = 'generated', origin = ?
                WHERE id = ?
                """,
                (place.kind, place.q, place.r, place.name, item.id),
            )
            return item.name
    name = _free_name(conn, "world_landmarks", place.name)
    add_landmark(
        conn,
        name,
        place.kind,
        (place.q, place.r),
        note=note,
        source="generated",
        origin=place.name,
    )
    return name


def _find_hidden(
    conn: sqlite3.Connection, atlas: Atlas, path: Collection[Hex], came_from: Hex
) -> list[str]:
    """Reveal what the party enters or passes beside. It did not notice what was beside it when
    it set out, so leaving does not give that away."""
    found = []
    for item in hidden_places(conn, atlas):
        spot = item.q, item.r
        is_beside = any(distance(spot, place) == 1 for place in path)
        if spot in path or (is_beside and distance(spot, came_from) > 1):
            found.append(reveal(conn, item))
    return found


def visit(
    conn: sqlite3.Connection,
    atlas: Atlas,
    places: Collection[Hex],
    turn_id: int | None,
    *,
    came_from: Hex | None = None,
) -> list[str]:
    """Mark hexes as visited and find what is there and beside them.

    Returns the names of the author's hidden places among it. Without came_from, where the
    party set out, they stay hidden.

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
    _find_places(conn, atlas, seen)
    _find_realms(conn, atlas, seen)
    return [] if came_from is None else _find_hidden(conn, atlas, places, came_from)


# --- Setting up --------------------------------------------------------------


def _is_set_up(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM world_hexes LIMIT 1").fetchone() is not None


def _new_seed() -> int:
    return secrets.randbelow(generator.MAX_SEED + 1)


def _start_in(atlas: Atlas, terrain: str | None) -> Hex:
    """Where a campaign starts in the world of a seed the player chose."""
    start = atlas.find_start(terrain)
    if start is None:
        wanted = terrain or "good starting place"
        raise Conflict(f"This seed has no {wanted} near its middle. Try another seed or terrain")
    return start


def _find_world(seed: int, terrain: str | None) -> tuple[Atlas, Hex]:
    """A world with the wanted start, trying this seed first. Not every world has every
    terrain near its origin."""
    for _ in range(MAX_SEEDS):
        atlas = Atlas(seed)
        start = atlas.find_start(terrain)
        if start is not None:
            return atlas, start
        seed = _new_seed()
    raise Conflict("No world with that starting terrain was found; try again")


def _anchored_world(blueprint: Blueprint, seed: int | None) -> AnchoredAtlas:
    """The world with the blueprint's places. A seed the player chose is never swapped."""
    seeds = [seed] if seed is not None else (_new_seed() for _ in range(MAX_SEEDS))
    return AnchoredAtlas(*world_layout.find(blueprint, seeds))


def _choose_world(
    *,
    terrain: str | None,
    seed: int | None,
    blueprint: Blueprint | None = None,
    first: int | None = None,
) -> tuple[Atlas, Hex]:
    """The world and where in it to start, the same for a preview as for a campaign.

    seed is the player's choice, while first is only where the search for a plain world begins.
    """
    if blueprint is not None and world_layout.is_anchored(blueprint):
        atlas = _anchored_world(blueprint, seed)
        return atlas, atlas.find_start(None)
    if seed is None:
        return _find_world(_new_seed() if first is None else first, terrain)
    atlas = Atlas(seed)
    return atlas, _start_in(atlas, terrain)


def _land(atlas: Atlas, start: Hex, radius: int) -> dict[str, Any]:
    """The fields of WorldPreview."""
    return {
        "seed": atlas.seed,
        "position": Position(q=start[0], r=start[1]),
        "terrain": atlas.terrain_at(start),
        "hexes": [
            PreviewHex(q=place[0], r=place[1], terrain=atlas.terrain_at(place))
            for place in in_range(start, radius)
        ],
    }


def preview(*, terrain: str | None = None, seed: int | None = None) -> WorldPreview:
    """The land around the start of a world, which set_up() makes from the same seed and
    terrain. Nothing is stored, and what there is to find is not revealed."""
    atlas, start = _choose_world(terrain=terrain, seed=seed)
    return WorldPreview(**_land(atlas, start, PREVIEW_RADIUS))


def preview_blueprint(blueprint: Blueprint) -> BlueprintMap:
    """As preview(), with the places from the blueprint that the players know."""
    wanted = blueprint.start
    atlas, start = _choose_world(terrain=wanted.terrain, seed=wanted.seed, blueprint=blueprint)
    if not isinstance(atlas, AnchoredAtlas):
        return BlueprintMap(**_land(atlas, start, PREVIEW_RADIUS), places=[], warnings=[])
    # Hidden places must not be counted, or the size of the map would give them away.
    known = [item for item in atlas.layout.places if item.known]
    steps = [distance(start, (item.q, item.r)) for item in known]
    radius = max([PREVIEW_RADIUS, *(n for n in steps if n <= MAX_PREVIEW_RADIUS)])
    return BlueprintMap(
        **_land(atlas, start, radius),
        places=[MapPlace(name=i.name, kind=i.kind, q=i.q, r=i.r) for i in known],
        warnings=world_layout.review(blueprint, atlas.layout),
    )


def _add_authored(conn: sqlite3.Connection, layout: Layout) -> bool:
    """Put the author's known places on the map, and return whether one is at the start."""
    start, has_home = (layout.start.q, layout.start.r), False
    for item in layout.places:
        if item.known:
            place = (item.q, item.r)
            note = "" if has_home or place != start else "Where the story began."
            has_home = has_home or place == start
            # As generated, since they are part of the world and cannot be deleted.
            add_landmark(
                conn, item.name, item.kind, place, note=note, source="generated", origin=item.name
            )
    return has_home


def set_up(
    conn: sqlite3.Connection,
    *,
    terrain: str | None = None,
    seed: int | None = None,
    replace: bool = False,
    blueprint: Blueprint | None = None,
) -> None:
    """Start a new world, with the party in a settlement and the area around it known.

    If the blueprint has places on the map, they and its start decide instead of terrain.
    """
    old, was_set_up = read_world(conn), _is_set_up(conn)
    if was_set_up and not replace:
        raise Conflict("This campaign already has a world")
    first = None if old is None or was_set_up else old.seed
    atlas, start = _choose_world(terrain=terrain, seed=seed, blueprint=blueprint, first=first)
    layout = atlas.layout if isinstance(atlas, AnchoredAtlas) else None

    tables = ("hexes", "landmarks", "realms", "events", "journeys")
    for table in (*(f"world_{name}" for name in tables), "world"):
        conn.execute(f"DELETE FROM {table}")
    conn.execute("DELETE FROM campaign_meta WHERE key = ?", (LAYOUT_KEY,))
    if layout is not None:
        conn.execute(
            "INSERT INTO campaign_meta (key, value) VALUES (?, ?)",
            (LAYOUT_KEY, layout.model_dump_json()),
        )
    conn.execute(
        """
        INSERT INTO world (id, seed, generator_version, enabled, q, r, minutes, tick_turn)
        VALUES (1, ?, ?, 1, ?, ?, ?, ?)
        """,
        (
            atlas.seed,
            atlas.version,
            *start,
            START_MINUTES,
            relationship_service.turns_played(conn),
        ),
    )
    # First, as they keep their names if a generated place has the same one.
    has_home = layout is not None and _add_authored(conn, layout)
    here = atlas.place_at(start)
    if not has_home and (here is None or here.kind not in generator.SETTLEMENTS):
        home = atlas.home_at(start)
        name = _free_name(conn, "world_landmarks", home.name, atlas.place_names)
        note = "Where the story began."
        add_landmark(conn, name, home.kind, start, note=note, source="player")
    # The realm of the start first, then outwards from there.
    zone = sorted(in_range(start, START_ZONE), key=lambda place: distance(start, place))
    _find_places(conn, atlas, zone)
    _find_realms(conn, atlas, zone)
    visit(conn, atlas, [start], None)


def set_enabled(conn: sqlite3.Connection, enabled: bool) -> None:
    """Turning the world off keeps the map."""
    if enabled and not _is_set_up(conn):
        raise Conflict("Set up the world first")
    conn.execute("UPDATE world SET enabled = ?", (int(enabled),))


# --- Showing it to the player ------------------------------------------------


def describe_time(minutes: int) -> str:
    day, rest = divmod(minutes, DAY)
    return f"Day {day + 1}, {rest // 60:02}:{rest % 60:02}"


def attitude(tension: int) -> Attitude:
    if tension >= 9:
        return "At war"
    if tension >= 7:
        return "Hostile"
    if tension >= 5:
        return "Wary"
    return "Friendly" if tension >= 2 else "Allied"


def _landmark_out(item: Landmark, here: Hex) -> LandmarkOut:
    place = (item.q, item.r)
    return LandmarkOut(
        **item.model_dump(exclude={"name_key", "origin"}),
        distance=distance(here, place),
        direction=direction_to(here, place),
    )


def _rumor_out(item: Rumor, here: Hex, minutes: int) -> RumorOut:
    place = (item.q, item.r)
    return RumorOut(
        **item.model_dump(exclude={"minutes", "expires"}),
        days_ago=max(0, minutes // DAY - item.minutes // DAY),
        distance=distance(here, place),
        direction=direction_to(here, place),
    )


def realms_out(stored: Realms) -> list[RealmOut]:
    names = {realm.id: realm.name for realm in stored.realms}
    relations: dict[int, list[RelationOut]] = {realm_id: [] for realm_id in names}
    for item in stored.relations:
        for one, other in ((item.realm_a, item.realm_b), (item.realm_b, item.realm_a)):
            relations[one].append(
                RelationOut(name=names[other], attitude=attitude(item.tension))
            )
    return [
        RealmOut(**realm.model_dump(), relations=relations[realm.id]) for realm in stored.realms
    ]


def _hexes_out(
    conn: sqlite3.Connection, atlas: Atlas, center: Hex, radius: int, realm_ids: dict[Hex, int]
) -> list[HexOut]:
    """The discovered hexes in an area. One step more is read, as neighbours are seen."""
    rows = conn.execute(
        """
        SELECT q, r FROM world_hexes
        WHERE q BETWEEN :q - :reach AND :q + :reach AND r BETWEEN :r - :reach AND :r + :reach
        """,
        {"q": center[0], "r": center[1], "reach": radius + 1},
    )
    visited = {(row["q"], row["r"]) for row in rows}
    seen = visited | {near for place in visited for near in neighbours(place)}
    return [
        HexOut(
            q=place[0],
            r=place[1],
            terrain=atlas.terrain_at(place),
            visited=place in visited,
            realm_id=realm_ids.get(atlas.realm_at(place)),
        )
        for place in sorted(seen)
        if in_bounds(place) and distance(center, place) <= radius
    ]


def _map(conn: sqlite3.Connection, world: World, center: Hex | None, radius: int) -> MapOut:
    atlas, here = read_atlas(conn), (world.q, world.r)
    center = center or here
    stored = read_realms(conn)
    realm_ids = {(realm.cell_x, realm.cell_y): realm.id for realm in stored.realms}
    rumors = [
        _rumor_out(item, here, world.minutes)
        for item in read_rumors(conn)
        if item.expires > world.minutes
    ]
    landmarks = [_landmark_out(item, here) for item in read_landmarks(conn)]
    return MapOut(
        seed=world.seed,
        position=Position(q=world.q, r=world.r),
        center=Position(q=center[0], r=center[1]),
        time=describe_time(world.minutes),
        weather=atlas.weather_at(here, world.minutes // DAY),
        terrain=atlas.terrain_at(here),
        realm_id=realm_ids.get(atlas.realm_at(here)),
        hexes=_hexes_out(conn, atlas, center, radius, realm_ids),
        landmarks=sorted(landmarks, key=lambda item: (item.distance, item.id)),
        realms=realms_out(stored),
        rumors=rumors[::-1],
    )


def read_view(
    conn: sqlite3.Connection, *, center: Hex | None = None, radius: int = MAX_VIEW_RADIUS
) -> WorldOut:
    world = read_active(conn)
    return WorldOut(
        enabled=world is not None,
        is_set_up=_is_set_up(conn),
        map=_map(conn, world, center, radius) if world else None,
    )


# --- Edits by the player -----------------------------------------------------


def _require_active(conn: sqlite3.Connection) -> World:
    world = read_active(conn)
    if world is None:
        raise Conflict("The world is off in this campaign")
    return world


def move_party(conn: sqlite3.Connection, place: Hex) -> None:
    """Put the party anywhere. It takes no time, as it corrects the map."""
    world = _require_active(conn)
    here = world.q, world.r
    visit(conn, read_atlas(conn), [place], None, came_from=here if place != here else None)
    write_position(conn, place)


def _get_landmark(conn: sqlite3.Connection, landmark_id: int) -> LandmarkOut:
    world = _require_active(conn)
    for item in read_landmarks(conn):
        if item.id == landmark_id:
            return _landmark_out(item, (world.q, world.r))
    raise NotFound("Place not found")


def _require_key(name: str) -> str:
    key = name_key(name)
    if not key:
        raise Conflict("The name needs at least one visible character")
    return key


def create_landmark(
    conn: sqlite3.Connection, *, name: str, kind: str, q: int, r: int, note: str
) -> LandmarkOut:
    _require_active(conn)
    _require_key(name)
    try:
        landmark_id = add_landmark(conn, name, kind, (q, r), note=note, source="player")
    except sqlite3.IntegrityError as exc:
        raise Conflict("There is already a place with this name") from exc
    return _get_landmark(conn, landmark_id)


def update_landmark(
    conn: sqlite3.Connection, landmark_id: int, changes: dict[str, Any]
) -> LandmarkOut:
    item = _get_landmark(conn, landmark_id).model_copy(update=changes)
    try:
        conn.execute(
            """
            UPDATE world_landmarks SET name = ?, name_key = ?, kind = ?, note = ? WHERE id = ?
            """,
            (item.name, _require_key(item.name), item.kind, item.note, landmark_id),
        )
    except sqlite3.IntegrityError as exc:
        raise Conflict("There is already a place with this name") from exc
    return item


def delete_landmark(conn: sqlite3.Connection, landmark_id: int) -> None:
    if _get_landmark(conn, landmark_id).source == "generated":
        raise Forbidden("This place is part of the world. You can rename it instead")
    conn.execute("DELETE FROM world_landmarks WHERE id = ?", (landmark_id,))


def update_realm(conn: sqlite3.Connection, realm_id: int, changes: dict[str, Any]) -> RealmOut:
    _require_active(conn)
    realm = next((item for item in realms_out(read_realms(conn)) if item.id == realm_id), None)
    if realm is None:
        raise NotFound("Realm not found")
    realm = realm.model_copy(update=changes)
    try:
        conn.execute(
            "UPDATE world_realms SET name = ?, name_key = ?, note = ? WHERE id = ?",
            (realm.name, _require_key(realm.name), realm.note, realm_id),
        )
    except sqlite3.IntegrityError as exc:
        raise Conflict("There is already a realm with this name") from exc
    return realm
