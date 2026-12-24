"""Campaign state: read it, apply validated changes, edit, snapshot and restore it.

Functions that write must run inside the caller's transaction(), so a turn's
messages, snapshot and state changes are saved together or not at all.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from pydantic import ValidationError

from app.db.connection import utc_now
from app.errors import Conflict, Forbidden, NotFound
from app.schemas.game import CoinsOut, ItemOut, JournalEntryOut, JournalPage, StateOut
from app.schemas.state import CampaignState, ItemChange, NpcUpdate, StateChanges
from app.services import character_service, party_service
from app.services.names import name_key

AMBIENCE_TRACKS = frozenset({"tavern", "harbor_night", "dungeon", "combat"})
MAX_TOTAL_CP = 10**12
MAX_QUANTITY = 10**9
MAX_DISPOSITION = 100
# Each snapshot holds the whole journal, so old ones are dropped.
SNAPSHOTS_KEPT = 20


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(value, high))


def _read_without_journal(conn: sqlite3.Connection) -> CampaignState:
    # The row can be missing in an imported database; the defaults then apply.
    row = conn.execute(
        "SELECT total_cp, in_combat, ambience FROM campaign_state WHERE id = 1"
    ).fetchone()
    return CampaignState(
        **(dict(row) if row else {}),
        items=[dict(r) for r in conn.execute("SELECT * FROM inventory_items ORDER BY id")],
        npcs=[dict(r) for r in conn.execute("SELECT * FROM npcs ORDER BY id")],
        journal=[],
        characters=character_service.read_all(conn),
    )


def read_state(conn: sqlite3.Connection) -> CampaignState:
    journal = [dict(r) for r in conn.execute("SELECT * FROM journal_entries ORDER BY id")]
    return CampaignState(**{**_read_without_journal(conn).model_dump(), "journal": journal})


# --- Showing it to the player ------------------------------------------------


def to_coins(total_cp: int) -> CoinsOut:
    pp, rest = divmod(total_cp, 1000)
    gp, rest = divmod(rest, 100)
    sp, cp = divmod(rest, 10)
    amounts = ((pp, "p"), (gp, "g"), (sp, "s"), (cp, "c"))
    label = " ".join(f"{count}{unit}" for count, unit in amounts if count) or "0s"
    return CoinsOut(total_cp=total_cp, pp=pp, gp=gp, sp=sp, cp=cp, label=label)


def read_overview(conn: sqlite3.Connection) -> StateOut:
    """Everything except the journal, which can be long."""
    # One read transaction, so a turn saved meanwhile is seen fully or not at all.
    conn.execute("BEGIN")
    try:
        state = _read_without_journal(conn)
        latest = conn.execute(
            "SELECT MAX(id) FROM journal_entries WHERE turn_id IS NOT NULL"
        ).fetchone()[0]
    finally:
        conn.execute("ROLLBACK")
    return StateOut(
        coins=to_coins(state.total_cp),
        ambience=state.ambience,
        items=[item.model_dump() for item in state.items],
        npcs=[npc.model_dump() for npc in state.npcs],
        characters=[character_service.to_out(item) for item in state.characters or []],
        latest_journal_id=latest,
    )


def _to_entry(row: sqlite3.Row) -> JournalEntryOut:
    return JournalEntryOut(**dict(row), is_player_note=row["turn_id"] is None)


def list_journal(conn: sqlite3.Connection, *, before: int | None, limit: int) -> JournalPage:
    """The latest entries, or the ones just before a given entry id."""
    rows = conn.execute(
        """
        SELECT * FROM journal_entries WHERE :before IS NULL OR id < :before
        ORDER BY id DESC LIMIT :limit
        """,
        {"before": before, "limit": limit + 1},
    ).fetchall()
    return JournalPage(
        entries=[_to_entry(row) for row in rows[:limit]], has_more=len(rows) > limit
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


def apply_changes(conn: sqlite3.Connection, turn_id: int, changes: StateChanges) -> list[str]:
    """Apply one turn's changes. The caller ensures this happens once per turn.

    Returns lines about the party for the player, such as the damage rolled.
    """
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
    return party_service.apply_changes(conn, changes)


# --- Edits by the player -----------------------------------------------------


def add_coins(conn: sqlite3.Connection, delta_cp: int) -> CoinsOut:
    """Add coins, or remove them with a negative amount. The total stops at zero."""
    state = _read_without_journal(conn)
    total_cp = _clamp(state.total_cp + delta_cp, 0, MAX_TOTAL_CP)
    _write_scalars(conn, total_cp, state.in_combat, state.ambience)
    return to_coins(total_cp)


def _get_item(conn: sqlite3.Connection, item_id: int) -> ItemOut:
    row = conn.execute("SELECT * FROM inventory_items WHERE id = ?", (item_id,)).fetchone()
    if row is None:
        raise NotFound("Item not found")
    return ItemOut(**dict(row))


def create_item(conn: sqlite3.Connection, *, name: str, quantity: int, note: str) -> ItemOut:
    try:
        cursor = conn.execute(
            "INSERT INTO inventory_items (name, name_key, quantity, note) VALUES (?, ?, ?, ?)",
            (name, name_key(name), quantity, note),
        )
    except sqlite3.IntegrityError as exc:
        raise Conflict("There is already an item with this name") from exc
    return _get_item(conn, cursor.lastrowid)


def update_item(conn: sqlite3.Connection, item_id: int, changes: dict[str, Any]) -> ItemOut:
    item = _get_item(conn, item_id).model_copy(update=changes)
    try:
        conn.execute(
            """
            UPDATE inventory_items SET name = ?, name_key = ?, quantity = ?, note = ?
            WHERE id = ?
            """,
            (item.name, name_key(item.name), item.quantity, item.note, item_id),
        )
    except sqlite3.IntegrityError as exc:
        raise Conflict("There is already an item with this name") from exc
    return item


def delete_item(conn: sqlite3.Connection, item_id: int) -> None:
    _get_item(conn, item_id)
    conn.execute("DELETE FROM inventory_items WHERE id = ?", (item_id,))


def _get_entry(conn: sqlite3.Connection, entry_id: int) -> JournalEntryOut:
    row = conn.execute("SELECT * FROM journal_entries WHERE id = ?", (entry_id,)).fetchone()
    if row is None:
        raise NotFound("Journal entry not found")
    return _to_entry(row)


def _require_note(conn: sqlite3.Connection, entry_id: int) -> None:
    if not _get_entry(conn, entry_id).is_player_note:
        raise Forbidden("Entries by the Dungeon Master cannot be changed")


def create_note(conn: sqlite3.Connection, text: str) -> JournalEntryOut:
    """Save a player's note. Having no turn is what marks it as one."""
    cursor = conn.execute(
        "INSERT INTO journal_entries (turn_id, text, created_at) VALUES (NULL, ?, ?)",
        (text, utc_now()),
    )
    return _get_entry(conn, cursor.lastrowid)


def update_note(conn: sqlite3.Connection, entry_id: int, text: str) -> JournalEntryOut:
    _require_note(conn, entry_id)
    conn.execute("UPDATE journal_entries SET text = ? WHERE id = ?", (text, entry_id))
    return _get_entry(conn, entry_id)


def delete_note(conn: sqlite3.Connection, entry_id: int) -> None:
    _require_note(conn, entry_id)
    conn.execute("DELETE FROM journal_entries WHERE id = ?", (entry_id,))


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
        # A snapshot from before characters existed says nothing about them.
        if state.characters is not None:
            character_service.replace_all(conn, state.characters)
    except (ValidationError, sqlite3.IntegrityError, OverflowError) as exc:
        raise Conflict("The saved state for this turn is damaged") from exc
