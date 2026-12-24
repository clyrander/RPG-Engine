"""Campaign state: read it, apply validated changes, snapshot and restore it.

Functions that write must run inside the caller's transaction(), so a turn's
messages, snapshot and state changes are saved together or not at all.
"""

from __future__ import annotations

import sqlite3
import unicodedata

from pydantic import ValidationError

from app.db.connection import utc_now
from app.errors import Conflict
from app.schemas.state import CampaignState, ItemChange, NpcUpdate, StateChanges

AMBIENCE_TRACKS = frozenset({"tavern", "harbor_night", "dungeon", "combat"})
MAX_TOTAL_CP = 10**12
MAX_QUANTITY = 10**9
MAX_DISPOSITION = 100
# Each snapshot holds the whole journal, so old ones are dropped.
SNAPSHOTS_KEPT = 20


def name_key(name: str) -> str:
    """Key for matching names. SQLite's NOCASE only folds ASCII, so not å, ä or ö."""
    folded = unicodedata.normalize("NFKC", name).casefold()
    return " ".join(unicodedata.normalize("NFKC", folded).split())


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(value, high))


def read_state(conn: sqlite3.Connection) -> CampaignState:
    # The row can be missing in an imported database; the defaults then apply.
    row = conn.execute(
        "SELECT total_cp, in_combat, ambience FROM campaign_state WHERE id = 1"
    ).fetchone()
    return CampaignState(
        **(dict(row) if row else {}),
        items=[dict(r) for r in conn.execute("SELECT * FROM inventory_items ORDER BY id")],
        npcs=[dict(r) for r in conn.execute("SELECT * FROM npcs ORDER BY id")],
        journal=[dict(r) for r in conn.execute("SELECT * FROM journal_entries ORDER BY id")],
    )


# --- Applying changes --------------------------------------------------------


def _write_scalars(
    conn: sqlite3.Connection, total_cp: int, in_combat: bool, ambience: str | None
) -> None:
    conn.execute(
        """
        INSERT INTO campaign_state (id, total_cp, in_combat, ambience) VALUES (1, ?, ?, ?)
        ON CONFLICT (id) DO UPDATE SET
            total_cp = excluded.total_cp,
            in_combat = excluded.in_combat,
            ambience = excluded.ambience
        """,
        (total_cp, int(in_combat), ambience),
    )


def _add_item(conn: sqlite3.Connection, item: ItemChange) -> None:
    conn.execute(
        """
        INSERT INTO inventory_items (name, name_key, quantity, note)
        VALUES (:name, :key, :quantity, COALESCE(:note, ''))
        ON CONFLICT (name_key) DO UPDATE SET
            quantity = MIN(quantity + excluded.quantity, :max),
            note = COALESCE(:note, note)
        """,
        {**item.model_dump(), "key": name_key(item.name), "max": MAX_QUANTITY},
    )


def _remove_item(conn: sqlite3.Connection, item: ItemChange) -> None:
    """Remove up to the quantity held. Items the party lacks are ignored."""
    key = name_key(item.name)
    conn.execute(
        "DELETE FROM inventory_items WHERE name_key = ? AND quantity <= ?",
        (key, item.quantity),
    )
    conn.execute(
        "UPDATE inventory_items SET quantity = quantity - ? WHERE name_key = ?",
        (item.quantity, key),
    )


def _update_npc(conn: sqlite3.Connection, update: NpcUpdate) -> None:
    key = name_key(update.name)
    row = conn.execute(
        "SELECT disposition FROM npcs WHERE name_key = ?", (key,)
    ).fetchone()
    disposition = _clamp(
        (row["disposition"] if row else 0) + update.disposition_delta,
        -MAX_DISPOSITION,
        MAX_DISPOSITION,
    )
    conn.execute(
        """
        INSERT INTO npcs (name, name_key, disposition, note)
        VALUES (:name, :key, :disposition, COALESCE(:note, ''))
        ON CONFLICT (name_key) DO UPDATE SET
            disposition = excluded.disposition,
            note = COALESCE(:note, note)
        """,
        {"name": update.name, "key": key, "disposition": disposition, "note": update.note},
    )


def apply_changes(conn: sqlite3.Connection, turn_id: int, changes: StateChanges) -> None:
    """Apply one turn's changes. The caller ensures this happens once per turn."""
    state = read_state(conn)
    _write_scalars(
        conn,
        _clamp(state.total_cp + changes.currency_delta.total_cp, 0, MAX_TOTAL_CP),
        state.in_combat if changes.in_combat is None else changes.in_combat,
        changes.ambience if changes.ambience in AMBIENCE_TRACKS else state.ambience,
    )
    # Add first, so something gained and used in the same turn is used up.
    for item in changes.add_items:
        _add_item(conn, item)
    for item in changes.remove_items:
        _remove_item(conn, item)
    for update in changes.npc_updates:
        _update_npc(conn, update)
    if changes.journal_entry:
        conn.execute(
            "INSERT INTO journal_entries (turn_id, text, created_at) VALUES (?, ?, ?)",
            (turn_id, changes.journal_entry, utc_now()),
        )


# --- Snapshots ---------------------------------------------------------------


def save_snapshot(conn: sqlite3.Connection, turn_id: int) -> None:
    """Store the current state on a turn. Call before apply_changes."""
    conn.execute(
        "UPDATE turns SET state_before = ? WHERE id = ?",
        (read_state(conn).model_dump_json(), turn_id),
    )
    conn.execute(
        """
        UPDATE turns SET state_before = NULL
        WHERE state_before IS NOT NULL AND id NOT IN (
            SELECT id FROM turns WHERE state_before IS NOT NULL ORDER BY id DESC LIMIT ?
        )
        """,
        (SNAPSHOTS_KEPT,),
    )


def restore_snapshot(conn: sqlite3.Connection, turn_id: int) -> None:
    """Put the state back to what it was before the latest completed turn.

    Only the state changes; the turn and its messages are left to the caller.
    """
    latest = conn.execute(
        "SELECT id, state_before FROM turns WHERE status = 'complete' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if latest is None or latest["id"] != turn_id:
        raise Conflict("Only the latest turn can be undone")
    if latest["state_before"] is None:
        raise Conflict("This turn has no saved state to return to")

    # Snapshots can come from an imported campaign, so they are not trusted.
    try:
        state = CampaignState.model_validate_json(latest["state_before"])
        for table in ("inventory_items", "npcs", "journal_entries"):
            conn.execute(f"DELETE FROM {table}")
        _write_scalars(conn, state.total_cp, state.in_combat, state.ambience)
        conn.executemany(
            """
            INSERT INTO inventory_items (id, name, name_key, quantity, note)
            VALUES (:id, :name, :name_key, :quantity, :note)
            """,
            [item.model_dump() for item in state.items],
        )
        conn.executemany(
            """
            INSERT INTO npcs (id, name, name_key, disposition, note)
            VALUES (:id, :name, :name_key, :disposition, :note)
            """,
            [npc.model_dump() for npc in state.npcs],
        )
        conn.executemany(
            """
            INSERT INTO journal_entries (id, turn_id, text, created_at)
            VALUES (:id, :turn_id, :text, :created_at)
            """,
            [entry.model_dump() for entry in state.journal],
        )
    except (ValidationError, sqlite3.IntegrityError, OverflowError) as exc:
        raise Conflict("The saved state for this turn is damaged") from exc
