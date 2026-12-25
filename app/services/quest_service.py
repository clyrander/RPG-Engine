"""Quests in a campaign's database.

Functions that write must run inside the caller's transaction().
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from typing import Any

from app.errors import Conflict, NotFound
from app.schemas.quest import Quest, QuestOut, QuestUpdate
from app.services.names import name_key


def read_all(conn: sqlite3.Connection) -> list[Quest]:
    return [Quest(**dict(row)) for row in conn.execute("SELECT * FROM quests ORDER BY id")]


def check_all(conn: sqlite3.Connection) -> None:
    """Raise ValueError if an imported database holds an invalid quest."""
    for quest in read_all(conn):
        # A wrong key would allow two quests with the same title.
        if quest.title_key != name_key(quest.title):
            raise ValueError("A quest has the wrong title key")


def replace_all(conn: sqlite3.Connection, quests: Iterable[Quest]) -> None:
    """Make these the only quests, keeping their ids."""
    conn.execute("DELETE FROM quests")
    conn.executemany(
        """
        INSERT INTO quests (id, title, title_key, status, note)
        VALUES (:id, :title, :title_key, :status, :note)
        """,
        [quest.model_dump() for quest in quests],
    )


def to_out(quest: Quest) -> QuestOut:
    return QuestOut(**quest.model_dump(exclude={"title_key"}))


def apply_updates(conn: sqlite3.Connection, updates: Iterable[QuestUpdate]) -> list[str]:
    """Add and change quests. Returns lines for the player about what is new or over."""
    notes = []
    for update in updates:
        key = name_key(update.title)
        old = conn.execute("SELECT * FROM quests WHERE title_key = ?", (key,)).fetchone()
        title = old["title"] if old else update.title
        conn.execute(
            """
            INSERT INTO quests (title, title_key, status, note)
            VALUES (:title, :key, :status, COALESCE(:note, ''))
            ON CONFLICT (title_key) DO UPDATE SET
                status = excluded.status,
                note = COALESCE(:note, note)
            """,
            {**update.model_dump(), "key": key},
        )
        if update.status != (old["status"] if old else None):
            label = {"active": "New quest" if old is None else "Quest resumed"}
            notes.append(f"{label.get(update.status, f'Quest {update.status}')}: {title}")
    return notes


# --- Edits by the player -----------------------------------------------------


def _get(conn: sqlite3.Connection, quest_id: int) -> Quest:
    row = conn.execute("SELECT * FROM quests WHERE id = ?", (quest_id,)).fetchone()
    if row is None:
        raise NotFound("Quest not found")
    return Quest(**dict(row))


def create(conn: sqlite3.Connection, *, title: str, note: str) -> QuestOut:
    try:
        cursor = conn.execute(
            "INSERT INTO quests (title, title_key, status, note) VALUES (?, ?, 'active', ?)",
            (title, name_key(title), note),
        )
    except sqlite3.IntegrityError as exc:
        raise Conflict("There is already a quest with this title") from exc
    return to_out(_get(conn, cursor.lastrowid))


def update(conn: sqlite3.Connection, quest_id: int, changes: dict[str, Any]) -> QuestOut:
    quest = _get(conn, quest_id).model_copy(update=changes)
    try:
        conn.execute(
            "UPDATE quests SET title = ?, title_key = ?, status = ?, note = ? WHERE id = ?",
            (quest.title, name_key(quest.title), quest.status, quest.note, quest_id),
        )
    except sqlite3.IntegrityError as exc:
        raise Conflict("There is already a quest with this title") from exc
    return to_out(quest)


def delete(conn: sqlite3.Connection, quest_id: int) -> None:
    _get(conn, quest_id)
    conn.execute("DELETE FROM quests WHERE id = ?", (quest_id,))
