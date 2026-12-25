"""Relationships: what characters feel about the party and about each other.

A score is a lasting bond plus a mood that fades. Fading is calculated from the number of
completed turns when a relationship is read, so undoing turns reverses it and a turn
without events writes nothing.

Functions that write must run inside the caller's transaction().
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable

from app.errors import Conflict, NotFound
from app.schemas.relationship import (
    MAX_MOOD,
    MAX_SCORE,
    PARTY,
    EventKind,
    EventOut,
    Label,
    Relationship,
    RelationshipOut,
    RelationshipUpdate,
)
from app.services.names import name_key

# The most one relationship can change in a turn. Together they stay within the larger.
MAX_MINOR_CHANGE = 2
MAX_MAJOR_CHANGE = 4
# A mood moves one point toward 0 each time this many turns pass.
MOOD_TURNS = 10
# Minor events are forgotten after this many turns, or when newer ones push them out.
MINOR_EVENT_TURNS = 20
MINOR_EVENTS_KEPT = 3
# Events remembered per relationship and turn.
MAX_EVENTS_PER_TURN = 3
# The first score of a companion, in the middle of what _label() calls the same.
STARTING_SCORES = {"hostile": -8, "wary": -4, "neutral": 0, "friendly": 4, "allied": 8}
# What a Dungeon Master may call the party instead of "party".
PARTY_KEYS = frozenset({PARTY, "the party", "player", "the player", "player character", "pc"})


def _limit(value: int, limit: int) -> int:
    return max(-limit, min(value, limit))


# --- Reading -----------------------------------------------------------------


def turns_played(conn: sqlite3.Connection) -> int:
    """The number of completed turns, which is the clock that feelings fade by."""
    return conn.execute("SELECT COUNT(*) FROM turns WHERE status = 'complete'").fetchone()[0]


def number_of_turn(conn: sqlite3.Connection, turn_id: int) -> int:
    """The number a turn has once completed. Turns complete in id order."""
    earlier = conn.execute(
        "SELECT COUNT(*) FROM turns WHERE status = 'complete' AND id < ?", (turn_id,)
    ).fetchone()[0]
    return earlier + 1


def read_all(conn: sqlite3.Connection) -> list[Relationship]:
    events: dict[int, list[dict[str, object]]] = {}
    for row in conn.execute("SELECT * FROM relationship_events ORDER BY id"):
        events.setdefault(row["relationship_id"], []).append(dict(row))
    return [
        Relationship(**dict(row), events=events.get(row["id"], []))
        for row in conn.execute("SELECT * FROM relationships ORDER BY id")
    ]


def check_all(conn: sqlite3.Connection) -> None:
    """Raise ValueError if an imported database holds an invalid relationship."""
    for item in read_all(conn):
        # A wrong key would allow two relationships between the same characters.
        if (item.name_key, item.target_key) != (name_key(item.name), name_key(item.target)):
            raise ValueError("A relationship has the wrong name key")


def from_disposition(npc_id: int, name: str, key: str, disposition: int) -> Relationship | None:
    """What migration v7 makes of an NPC, for snapshots from before it.

    This must match its SQL exactly, or undoing an older turn would report edits that
    the player never made.
    """
    size = (abs(disposition) + 5) // 10
    if size == 0 or not key:
        return None
    return Relationship(
        id=npc_id, name=name, name_key=key, bond=size if disposition > 0 else -size
    )


def _settled(item: Relationship, now: int) -> tuple[int, int]:
    """The mood after fading, and the turn it had that value from."""
    steps = max(0, now - item.mood_turn) // MOOD_TURNS
    size = max(0, abs(item.mood) - steps)
    return size if item.mood > 0 else -size, item.mood_turn + steps * MOOD_TURNS


def _label(score: int) -> Label:
    if abs(score) <= 2:
        return "Neutral"
    if score > 0:
        return "Allied" if score >= 7 else "Friendly"
    return "Hostile" if score <= -7 else "Wary"


def to_out(item: Relationship, now: int) -> RelationshipOut:
    mood, _ = _settled(item, now)
    score = item.bond + mood
    return RelationshipOut(
        id=item.id,
        name=item.name,
        name_key=item.name_key,
        toward=item.target or None,
        score=score,
        bond=item.bond,
        mood=mood,
        label=_label(score),
        events=[
            EventOut(id=event.id, kind=event.kind, text=event.text)
            for event in item.events
            if event.kind == "major" or now - event.turn_number < MINOR_EVENT_TURNS
        ],
    )


# --- Writing -----------------------------------------------------------------


def _insert(conn: sqlite3.Connection, item: Relationship, *, new: bool = False) -> int:
    values = item.model_dump(exclude={"events"})
    cursor = conn.execute(
        """
        INSERT INTO relationships
            (id, name, name_key, target, target_key, bond, mood, mood_turn)
        VALUES (:id, :name, :name_key, :target, :target_key, :bond, :mood, :mood_turn)
        """,
        # Without an id, SQLite picks the next one.
        values | {"id": None} if new else values,
    )
    return cursor.lastrowid


def _add_event(
    conn: sqlite3.Connection, relationship_id: int, kind: EventKind, text: str, now: int
) -> None:
    conn.execute(
        """
        INSERT INTO relationship_events (relationship_id, kind, text, turn_number)
        VALUES (?, ?, ?, ?)
        """,
        (relationship_id, kind, text, now),
    )
    conn.execute(
        """
        DELETE FROM relationship_events
        WHERE relationship_id = :id AND kind = 'minor' AND id NOT IN (
            SELECT id FROM relationship_events
            WHERE relationship_id = :id AND kind = 'minor' ORDER BY id DESC LIMIT :kept
        )
        """,
        {"id": relationship_id, "kept": MINOR_EVENTS_KEPT},
    )


def replace_all(conn: sqlite3.Connection, items: Iterable[Relationship]) -> None:
    """Make these the only relationships, keeping their ids."""
    conn.execute("DELETE FROM relationships")
    for item in items:
        _insert(conn, item)
        conn.executemany(
            """
            INSERT INTO relationship_events (id, relationship_id, kind, text, turn_number)
            VALUES (:id, :relationship_id, :kind, :text, :turn_number)
            """,
            [{**event.model_dump(), "relationship_id": item.id} for event in item.events],
        )


def _player_keys(conn: sqlite3.Connection) -> set[str]:
    return {
        row["name_key"]
        for row in conn.execute("SELECT name_key FROM characters WHERE role = 'pc'")
    }


def _target(toward: str, players: set[str]) -> str:
    """The name as stored. A single player character and the party are the same."""
    key = name_key(toward)
    return "" if not key or key in PARTY_KEYS or players == {key} else toward


# --- Changes by the Dungeon Master -------------------------------------------


def _changes(updates: list[RelationshipUpdate]) -> tuple[int, int]:
    """The change of bond and mood, limited by their sums so repeating adds nothing."""
    major = _limit(sum(u.delta for u in updates if u.kind == "major"), MAX_MAJOR_CHANGE)
    minor = _limit(sum(u.delta for u in updates if u.kind == "minor"), MAX_MINOR_CHANGE)
    return major, _limit(major + minor, MAX_MAJOR_CHANGE) - major


def _apply(
    conn: sqlite3.Connection, old: Relationship, updates: list[RelationshipUpdate], now: int
) -> None:
    """Apply one turn's updates to a relationship, which is new if its id is 0."""
    major, minor = _changes(updates)
    events = [update for update in updates if update.event][:MAX_EVENTS_PER_TURN]
    if not (major or minor or events):
        return
    mood, mood_turn = _settled(old, now)
    bond = _limit(old.bond + major, MAX_SCORE)
    # Whatever does not fit on the scale is lost, instead of hiding a later change.
    mood = _limit(bond + _limit(mood + minor, MAX_MOOD), MAX_SCORE) - bond
    if minor:
        mood_turn = now
    relationship_id = old.id
    if relationship_id:
        conn.execute(
            "UPDATE relationships SET bond = ?, mood = ?, mood_turn = ? WHERE id = ?",
            (bond, mood, mood_turn, relationship_id),
        )
    else:
        changed = old.model_copy(update={"bond": bond, "mood": mood, "mood_turn": mood_turn})
        relationship_id = _insert(conn, changed, new=True)
    for update in events:
        _add_event(conn, relationship_id, update.kind, update.event, now)


def apply_updates(
    conn: sqlite3.Connection, turn_id: int, updates: Iterable[RelationshipUpdate]
) -> None:
    """Apply what the Dungeon Master reported, except for feelings of the player's own."""
    players = _player_keys(conn)
    grouped: dict[tuple[str, str], list[RelationshipUpdate]] = {}
    for update in updates:
        holder, target = name_key(update.name), name_key(_target(update.toward, players))
        if holder and holder not in players | PARTY_KEYS and holder != target:
            grouped.setdefault((holder, target), []).append(update)
    if not grouped:
        return
    now = number_of_turn(conn, turn_id)
    stored = {(item.name_key, item.target_key): item for item in read_all(conn)}
    for (holder, target_key), group in grouped.items():
        new = Relationship(
            id=0,
            name=group[0].name,
            name_key=holder,
            target=_target(group[0].toward, players),
            target_key=target_key,
            mood_turn=now,
        )
        _apply(conn, stored.get((holder, target_key), new), group, now)


# --- Edits by the player -----------------------------------------------------


def _get(conn: sqlite3.Connection, relationship_id: int) -> RelationshipOut:
    for item in read_all(conn):
        if item.id == relationship_id:
            return to_out(item, turns_played(conn))
    raise NotFound("Relationship not found")


def create(conn: sqlite3.Connection, *, name: str, toward: str, score: int) -> RelationshipOut:
    players, key = _player_keys(conn), name_key(name)
    target = _target(toward, players)
    if not key or key in PARTY_KEYS:
        raise Conflict("Name one character whose feelings these are")
    if key == name_key(target) or (not target and players == {key}):
        raise Conflict("A character cannot have a relationship with themselves")
    item = Relationship(
        id=0,
        name=name,
        name_key=key,
        target=target,
        target_key=name_key(target),
        bond=score,
        mood_turn=turns_played(conn),
    )
    try:
        relationship_id = _insert(conn, item, new=True)
    except sqlite3.IntegrityError as exc:
        raise Conflict("This relationship already exists") from exc
    return _get(conn, relationship_id)


def start(conn: sqlite3.Connection, name: str, disposition: str) -> None:
    """Give a companion their first feelings about the party.

    Once the story has begun, feelings that already exist are left as they are.
    """
    key, score, now = name_key(name), STARTING_SCORES[disposition], turns_played(conn)
    if not key or key in PARTY_KEYS:
        return
    known = conn.execute(
        "SELECT id FROM relationships WHERE name_key = ? AND target_key = ''", (key,)
    ).fetchone()
    if known is None:
        if score:
            item = Relationship(id=0, name=name, name_key=key, bond=score, mood_turn=now)
            _insert(conn, item, new=True)
    elif now == 0:
        set_score(conn, known["id"], score)


def set_score(conn: sqlite3.Connection, relationship_id: int, score: int) -> RelationshipOut:
    """The player's word is lasting, so it becomes the bond and clears the mood."""
    _get(conn, relationship_id)
    conn.execute(
        "UPDATE relationships SET bond = ?, mood = 0, mood_turn = ? WHERE id = ?",
        (score, turns_played(conn), relationship_id),
    )
    return _get(conn, relationship_id)


def delete(conn: sqlite3.Connection, relationship_id: int) -> None:
    _get(conn, relationship_id)
    conn.execute("DELETE FROM relationships WHERE id = ?", (relationship_id,))


def create_event(
    conn: sqlite3.Connection, relationship_id: int, *, kind: EventKind, text: str
) -> RelationshipOut:
    """Add a memory. It leaves the score alone, which the player sets directly."""
    _get(conn, relationship_id)
    _add_event(conn, relationship_id, kind, text, turns_played(conn))
    return _get(conn, relationship_id)


def delete_event(conn: sqlite3.Connection, relationship_id: int, event_id: int) -> None:
    cursor = conn.execute(
        "DELETE FROM relationship_events WHERE id = ? AND relationship_id = ?",
        (event_id, relationship_id),
    )
    if cursor.rowcount == 0:
        raise NotFound("Memory not found")


def rename(conn: sqlite3.Connection, old_name: str, new_name: str) -> None:
    """Follow a renamed character.

    Where the new name already has the same relationship, that one is kept and the old
    one stays under the old name, so nothing is lost.
    """
    values = {"old": name_key(old_name), "name": new_name, "key": name_key(new_name)}
    for column in ("name", "target"):
        conn.execute(
            f"""
            UPDATE OR IGNORE relationships SET {column} = :name, {column}_key = :key
            WHERE {column}_key = :old
            """,
            values,
        )
