"""Campaign state: read it, apply validated changes, edit, snapshot and restore it.

Functions that write must run inside the caller's transaction(), so a turn's
messages, snapshot and state changes are saved together or not at all.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from app.db.connection import utc_now
from app.errors import Conflict, EditsWouldBeLost, Forbidden, NotFound
from app.schemas.character import PROFILE_FIELDS, Character, CharacterOut
from app.schemas.combat import Combat
from app.schemas.game import (
    CoinsOut,
    ItemOut,
    JournalEntryOut,
    JournalPage,
    StateOut,
    UndoOut,
)
from app.schemas.state import CampaignState, ItemChange, NpcUpdate, StateChanges
from app.schemas.world import Position
from app.services import (
    character_service,
    combat_service,
    notebook_service,
    party_service,
    quest_service,
    relationship_service,
    world_service,
    world_travel,
)
from app.services.names import name_key

AMBIENCE_TRACKS = frozenset({"tavern", "harbor_night", "dungeon", "combat"})
MAX_TOTAL_CP = 10**12
MAX_QUANTITY = 10**9
# 15 gp for each new player character.
STARTING_CP = 1500
# Each snapshot holds every item, person and sheet, so old ones are dropped.
SNAPSHOTS_KEPT = 20
# Rolled back like any part, but never named to the player, who cannot edit it.
NOTEBOOK = "notebook"
JOURNEYS = "journeys"
SECRET_PARTS = frozenset({NOTEBOOK, JOURNEYS})
# The parts of the state that are rolled back separately, as the player knows them.
PART_NAMES = {
    "total_cp": "coins",
    # Together with in_combat, as neither makes sense without the other.
    "combat": "combat",
    "ambience": "ambience",
    "items": "items",
    "npcs": "people",
    "characters": "characters",
    "relationships": "relationships",
    "quests": "quests",
    NOTEBOOK: "secrets",
    "position": "where the party is",
    "clock": "time",
    "landmarks": "places",
    "realms": "realms",
    "rumors": "rumors",
    JOURNEYS: "journeys",
}
# Not part of the state, but edited by the player and lost with the turn all the same.
EDITED_ANSWER = "the Dungeon Master's answer"
WORLD_PARTS = frozenset({"position", "clock", "landmarks", "realms", "rumors", JOURNEYS})


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(value, high))


def _read_without_journal(conn: sqlite3.Connection) -> CampaignState:
    # The row can be missing in an imported database; the defaults then apply.
    row = conn.execute(
        "SELECT total_cp, in_combat, ambience FROM campaign_state WHERE id = 1"
    ).fetchone()
    return CampaignState(
        **(dict(row) if row else {}),
        combat=combat_service.read(conn),
        items=[dict(r) for r in conn.execute("SELECT * FROM inventory_items ORDER BY id")],
        npcs=[dict(r) for r in conn.execute("SELECT * FROM npcs ORDER BY id")],
        journal=[],
        characters=character_service.read_all(conn),
        relationships=relationship_service.read_all(conn),
        quests=quest_service.read_all(conn),
        notebook=notebook_service.read(conn),
        **world_service.read_parts(conn),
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
        undo = _read_undo(conn)
        turns_played = relationship_service.turns_played(conn)
    finally:
        conn.execute("ROLLBACK")
    return StateOut(
        coins=to_coins(state.total_cp),
        in_combat=state.in_combat,
        combat=combat_service.to_out(state.combat, state.characters) if state.in_combat else None,
        ambience=state.ambience,
        items=[item.model_dump() for item in state.items],
        npcs=[npc.model_dump() for npc in state.npcs],
        relationships=[
            relationship_service.to_out(item, turns_played)
            for item in state.relationships or []
        ],
        characters=[character_service.to_out(item) for item in state.characters or []],
        quests=[quest_service.to_out(item) for item in state.quests or []],
        latest_journal_id=latest,
        undo=undo,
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


def _remove_item(conn: sqlite3.Connection, item: ItemChange) -> str | None:
    """Remove up to the quantity held. Returns a line for the player if that is too little."""
    key = name_key(item.name)
    held = conn.execute(
        "SELECT name, quantity FROM inventory_items WHERE name_key = ?", (key,)
    ).fetchone()
    if held is None:
        return f"The party has no {item.name}"
    conn.execute(
        "DELETE FROM inventory_items WHERE name_key = ? AND quantity <= ?",
        (key, item.quantity),
    )
    conn.execute(
        "UPDATE inventory_items SET quantity = quantity - ? WHERE name_key = ?",
        (item.quantity, key),
    )
    if held["quantity"] < item.quantity:
        return f"The party only had {held['quantity']} x {held['name']}, not {item.quantity}"
    return None


def _update_npc(conn: sqlite3.Connection, update: NpcUpdate) -> None:
    conn.execute(
        """
        INSERT INTO npcs (name, name_key, note) VALUES (:name, :key, COALESCE(:note, ''))
        ON CONFLICT (name_key) DO UPDATE SET note = COALESCE(:note, note)
        """,
        {"name": update.name, "key": name_key(update.name), "note": update.note},
    )


def apply_changes(
    conn: sqlite3.Connection,
    turn_id: int,
    changes: StateChanges,
    seen_position: Position | None = None,
) -> list[str]:
    """Apply one turn's changes. The caller ensures this happens once per turn.

    seen_position is where the party was when the Dungeon Master was asked. Returns
    lines for the player, such as the damage rolled or the way travelled.
    """
    state = read_state(conn)
    notes = []
    delta_cp = changes.currency_delta.total_cp
    if state.total_cp + delta_cp < 0:
        cost, held = to_coins(-delta_cp).label, to_coins(state.total_cp).label
        notes.append(f"The party could not afford {cost}: it only had {held}")
    fighting = changes.in_combat
    if fighting is None:
        # Enemies are only listed for a fight, even if the reply forgets to say so.
        fighting = state.in_combat or bool(changes.enemies)
    _write_scalars(
        conn,
        _clamp(state.total_cp + delta_cp, 0, MAX_TOTAL_CP),
        fighting,
        changes.ambience if changes.ambience in AMBIENCE_TRACKS else state.ambience,
    )
    # Add first, so something gained and used in the same turn is used up.
    for item in changes.add_items:
        _add_item(conn, item)
    for item in changes.remove_items:
        if note := _remove_item(conn, item):
            notes.append(note)
    for update in changes.npc_updates:
        _update_npc(conn, update)
    relationship_service.apply_updates(conn, turn_id, changes.relationship_updates)
    if changes.journal_entry:
        conn.execute(
            "INSERT INTO journal_entries (turn_id, text, created_at) VALUES (?, ?, ?)",
            (turn_id, changes.journal_entry, utc_now()),
        )
    notes += combat_service.apply_changes(
        conn, changes, was_fighting=state.in_combat, fighting=fighting
    )
    notes += party_service.apply_changes(conn, changes)
    # Last, as an enemy can have a sheet too.
    notes += combat_service.settle(conn)
    notes += quest_service.apply_updates(conn, changes.quest_updates)
    return notes + world_travel.apply_changes(conn, turn_id, changes, seen_position)


# --- Edits by the player -----------------------------------------------------


def add_coins(conn: sqlite3.Connection, delta_cp: int) -> CoinsOut:
    """Add coins, or remove them with a negative amount. The total stops at zero."""
    state = _read_without_journal(conn)
    total_cp = _clamp(state.total_cp + delta_cp, 0, MAX_TOTAL_CP)
    _write_scalars(conn, total_cp, state.in_combat, state.ambience)
    return to_coins(total_cp)


def create_character(conn: sqlite3.Connection, choices: dict[str, Any]) -> CharacterOut:
    """Create a character. Before the first turn, a player character also brings coins to
    the shared purse."""
    character = character_service.create(conn, choices)
    if character.role == "pc" and relationship_service.turns_played(conn) == 0:
        add_coins(conn, STARTING_CP)
    return character


def create_npc(conn: sqlite3.Connection, *, name: str, note: str) -> None:
    """Add someone the party knows when the campaign begins."""
    _update_npc(conn, NpcUpdate(name=name, note=note))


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
    """Store the current state on a turn. Call before apply_changes.

    The journal is left out, as its entries know which turn they are from.
    """
    conn.execute(
        "UPDATE turns SET state_before = ? WHERE id = ?",
        (_read_without_journal(conn).model_dump_json(), turn_id),
    )
    conn.execute(
        """
        UPDATE turns SET state_before = NULL, state_after = NULL
        WHERE state_before IS NOT NULL AND id NOT IN (
            SELECT id FROM turns WHERE state_before IS NOT NULL ORDER BY id DESC LIMIT ?
        )
        """,
        (SNAPSHOTS_KEPT,),
    )


def save_outcome(conn: sqlite3.Connection, turn_id: int) -> None:
    """Store the state a turn led to. Call after apply_changes.

    Comparing it with the current state later shows what the player edited since.
    """
    conn.execute(
        "UPDATE turns SET state_after = ? WHERE id = ?",
        (_read_without_journal(conn).model_dump_json(), turn_id),
    )


@dataclass(frozen=True)
class Rollback:
    """What undoing a turn puts back. Parts are keys of PART_NAMES."""

    before: CampaignState
    parts: tuple[str, ...]
    # What the player has edited as well, and maybe EDITED_ANSWER, or None if the turn is too old to tell.
    edited: tuple[str, ...] | None


def _load_snapshot(raw: str) -> CampaignState:
    """Snapshots can come from an imported campaign, so they are not trusted."""
    try:
        state = CampaignState.model_validate_json(raw)
        if state.relationships is None:
            # From before migration v7, which made the same of the stored people.
            found = (
                relationship_service.from_disposition(
                    npc.id, npc.name, npc.name_key, npc.disposition
                )
                for npc in state.npcs
            )
            state.relationships = [item for item in found if item is not None]
        return state
    except ValidationError as exc:
        raise Conflict("The saved state for this turn is damaged") from exc


def _fill_origins(state: CampaignState, now: CampaignState) -> None:
    """Snapshots from before migration v17 do not say which places are the author's."""
    known = {item.id: item.origin for item in now.landmarks or [] if item.source == "generated"}
    for item in state.landmarks or []:
        if item.origin is None:
            item.origin = known.get(item.id, "") if item.source == "generated" else ""


def _comparable(state: CampaignState, part: str) -> Any:
    """A part without portraits and profiles, which turns never change and undoing leaves
    alone."""
    value = getattr(state, part)
    if part == "combat":
        # Before migration v16 a fight had no details.
        return state.in_combat, value or Combat()
    if part != "characters" or value is None:
        return value
    return [item.model_dump(exclude={"avatar_path", *PROFILE_FIELDS}) for item in value]


def _with_current_profiles(before: CampaignState, now: CampaignState) -> list[Character]:
    """The characters to restore. An earlier portrait's file no longer exists."""
    # A class cannot be edited, so another one means that SQLite reused the id.
    current = {(item.id, item.class_name): item for item in now.characters or []}
    restored = []
    for item in before.characters or []:
        kept: dict[str, Any] = {"avatar_path": None}
        if found := current.get((item.id, item.class_name)):
            kept = {name: getattr(found, name) for name in ("avatar_path", *PROFILE_FIELDS)}
        restored.append(item.model_copy(update=kept))
    return restored


def plan_rollback(conn: sqlite3.Connection, turn_id: int) -> Rollback:
    """Find out what undoing the latest completed turn would do, changing nothing."""
    latest = conn.execute(
        """
        SELECT id, state_before, state_after FROM turns
        WHERE status = 'complete' ORDER BY id DESC LIMIT 1
        """
    ).fetchone()
    if latest is None or latest["id"] != turn_id:
        raise Conflict("Only the latest turn can be undone")
    if latest["state_before"] is None:
        raise Conflict("This turn has no saved state to return to")

    before = _load_snapshot(latest["state_before"])
    now = _read_without_journal(conn)
    _fill_origins(before, now)
    # A snapshot from before characters, quests, the notebook or journeys existed says nothing about
    # them, and one from another world, or from when there was none, nothing about this one.
    added = ("characters", "quests", NOTEBOOK, JOURNEYS)
    unknown = {part for part in added if getattr(before, part) is None}
    if before.world_seed is None or before.world_seed != now.world_seed:
        unknown |= WORLD_PARTS
    known = [part for part in PART_NAMES if part not in unknown]
    if latest["state_after"] is None:
        return Rollback(before, tuple(known), None)
    after = _load_snapshot(latest["state_after"])
    _fill_origins(after, now)
    parts = [part for part in known if _comparable(before, part) != _comparable(after, part)]
    edited = [
        part
        for part in parts
        if part not in SECRET_PARTS and _comparable(after, part) != _comparable(now, part)
    ]
    reworded = "SELECT 1 FROM messages WHERE turn_id = ? AND edited = 1"
    if conn.execute(reworded, (turn_id,)).fetchone():
        edited.append(EDITED_ANSWER)
    return Rollback(before, tuple(parts), tuple(edited))


def _lost_edits_message(edited: tuple[str, ...] | None) -> str:
    if edited is None:
        return (
            "This turn is from an older version of the app, so undoing it also undoes "
            "everything you have changed since, except your notes"
        )
    *others, last = [PART_NAMES.get(part, part) for part in edited]
    names = f"{', '.join(others)} and {last}" if others else last
    return f"Undoing this turn also undoes your own later changes to: {names}"


def _read_undo(conn: sqlite3.Connection) -> UndoOut | None:
    """The turn the player can undo, with a warning if that discards their edits."""
    latest = conn.execute(
        """
        SELECT id, client_turn_id FROM turns
        WHERE status = 'complete' ORDER BY id DESC LIMIT 1
        """
    ).fetchone()
    if latest is None:
        return None
    try:
        edited = plan_rollback(conn, latest["id"]).edited
    except Conflict:
        # A missing or damaged snapshot must not keep the page from loading.
        return None
    return UndoOut(
        client_turn_id=latest["client_turn_id"],
        warning=None if edited == () else _lost_edits_message(edited),
    )


def _follow_renames(conn: sqlite3.Connection, plan: Rollback, now: CampaignState) -> None:
    """Keep names matching when only characters or only relationships are rolled back."""
    if ("characters" in plan.parts) == ("relationships" in plan.parts):
        return
    # A class cannot be edited, so another one means that SQLite reused the id.
    earlier = {(item.id, item.class_name): item.name for item in plan.before.characters or []}
    for character in now.characters or []:
        old = earlier.get((character.id, character.class_name), character.name)
        if old != character.name:
            names = (old, character.name)
            if "characters" in plan.parts:
                names = names[::-1]
            relationship_service.rename(conn, *names)


def roll_back(conn: sqlite3.Connection, turn_id: int, *, discard_edits: bool = False) -> None:
    """Undo what the latest completed turn changed, leaving the rest of the state alone.

    Only the state and the turn's journal entries change; the turn and its messages are
    left to the caller.
    """
    plan = plan_rollback(conn, turn_id)
    if plan.edited != () and not discard_edits:
        raise EditsWouldBeLost(_lost_edits_message(plan.edited))

    before, now = plan.before, _read_without_journal(conn)
    total_cp, ambience = (
        getattr(before if part in plan.parts else now, part) for part in ("total_cp", "ambience")
    )
    fight = before if "combat" in plan.parts else now
    try:
        _write_scalars(conn, total_cp, fight.in_combat, ambience)
        if "combat" in plan.parts:
            combat_service.write(conn, before.combat or Combat())
        if "items" in plan.parts:
            conn.execute("DELETE FROM inventory_items")
            conn.executemany(
                """
                INSERT INTO inventory_items (id, name, name_key, quantity, note)
                VALUES (:id, :name, :name_key, :quantity, :note)
                """,
                [item.model_dump() for item in before.items],
            )
        if "npcs" in plan.parts:
            conn.execute("DELETE FROM npcs")
            conn.executemany(
                """
                INSERT INTO npcs (id, name, name_key, disposition, note)
                VALUES (:id, :name, :name_key, :disposition, :note)
                """,
                [npc.model_dump() for npc in before.npcs],
            )
        if "characters" in plan.parts:
            character_service.replace_all(conn, _with_current_profiles(before, now))
        if "relationships" in plan.parts:
            relationship_service.replace_all(conn, before.relationships or [])
        if "quests" in plan.parts:
            quest_service.replace_all(conn, before.quests or [])
        if NOTEBOOK in plan.parts:
            notebook_service.write(conn, before.notebook)
        world_parts = WORLD_PARTS.intersection(plan.parts)
        world_service.restore(conn, world_parts, {p: getattr(before, p) for p in world_parts})
        _follow_renames(conn, plan, now)
    except (sqlite3.IntegrityError, OverflowError) as exc:
        raise Conflict("The saved state for this turn is damaged") from exc
    conn.execute("DELETE FROM journal_entries WHERE turn_id = ?", (turn_id,))
