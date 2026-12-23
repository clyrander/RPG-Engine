"""Campaign state for party_rpg threads: XP and levels, party silver, inventory and clues.

A "story" is a row in the threads table. Every change made by a narrator reply is recorded as an
effect in that reply's turn snapshot, so regenerating or editing the turn reverses exactly those
changes and keeps whatever the player did by hand in the meantime.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Optional

import aiosqlite

from . import models
from .campaign_tags import MAX_QTY, MAX_SILVER
from .database import get_db

logger = logging.getLogger("clyrander.campaign")

# --- levels --------------------------------------------------------------------

XP_PER_LEVEL = 100
MAX_LEVEL = 100
MAX_HP = 9999
DEFAULT_HP_GAIN = 4
CLASS_HP_GAIN = {"fighter": 6, "barbarian": 6, "rogue": 4, "cleric": 4, "wizard": 3}


def xp_to_next(level: int) -> int:
    """Total XP at which a character of this level reaches the next one."""
    return level * XP_PER_LEVEL


def level_fields(level: int) -> dict:
    """party_members columns for a character placed directly at a level."""
    return {"level": level, "xp": (level - 1) * XP_PER_LEVEL, "xp_to_next": xp_to_next(level)}


def hp_gain(char_class: Optional[str]) -> int:
    """Max HP per level; the first known word decides, so "Elven Fighter" counts as a fighter."""
    for word in re.findall(r"\w+", (char_class or "").casefold()):
        if word in CLASS_HP_GAIN:
            return CLASS_HP_GAIN[word]
    return DEFAULT_HP_GAIN


# --- reading ---------------------------------------------------------------------

@dataclass
class CampaignState:
    silver: int
    members: list[models.PartyMember]  # including inactive ones
    items: list[dict]
    clues: list[dict]  # newest first


def _item(row) -> dict:
    return {**dict(row), "equipped": bool(row["equipped"]), "notes": row["notes"] or ""}


def _key(name: Optional[str]) -> str:
    return " ".join((name or "").split()).casefold()


async def _fetch(db: aiosqlite.Connection, query: str, params: tuple) -> list:
    cur = await db.execute(query, params)
    return list(await cur.fetchall())


async def _items(db: aiosqlite.Connection, story_id: int) -> list[dict]:
    return [_item(r) for r in await _fetch(
        db, "SELECT * FROM inventory_items WHERE story_id = ? ORDER BY equipped DESC, name COLLATE NOCASE, id",
        (story_id,))]


async def _silver(db: aiosqlite.Connection, story_id: int) -> int:
    rows = await _fetch(db, "SELECT silver FROM threads WHERE id = ?", (story_id,))
    return int(rows[0]["silver"] or 0) if rows else 0


async def load_state(story_id: int, undo: Optional[list[dict]] = None) -> CampaignState:
    """The story's campaign state; with `undo`, as it was before those effects (nothing is saved)."""
    async with get_db() as db:
        if undo:
            await db.execute("BEGIN IMMEDIATE")
            await undo_effects(db, story_id, undo)
        rows = await _fetch(db, "SELECT * FROM party_members WHERE thread_id = ? ORDER BY id", (story_id,))
        clues = await _fetch(db, "SELECT * FROM clues WHERE story_id = ? ORDER BY id DESC", (story_id,))
        state = CampaignState(await _silver(db, story_id), [models._party_member(r) for r in rows],
                              await _items(db, story_id), [dict(r) for r in clues])
        if undo:
            await db.rollback()
    return state


# --- manual changes (inventory and journal pages) ----------------------------------

async def set_silver(story_id: int, silver: int) -> None:
    async with get_db() as db:
        await db.execute("UPDATE threads SET silver = ? WHERE id = ?", (silver, story_id))
        await db.commit()


async def _get_row(table: str, row_id: int) -> Optional[aiosqlite.Row]:
    async with get_db() as db:
        rows = await _fetch(db, f"SELECT * FROM {table} WHERE id = ?", (row_id,))
    return rows[0] if rows else None


async def _update_row(table: str, allowed: tuple[str, ...], row_id: int, fields: dict) -> None:
    unknown = set(fields) - set(allowed)
    if unknown:
        raise ValueError(f"Unknown {table} fields: {', '.join(sorted(unknown))}")
    if not fields:
        return
    sets = ", ".join(f"{column} = ?" for column in fields)
    async with get_db() as db:
        await db.execute(f"UPDATE {table} SET {sets} WHERE id = ?", (*fields.values(), row_id))
        await db.commit()


async def _delete_row(table: str, row_id: int) -> None:
    async with get_db() as db:
        await db.execute(f"DELETE FROM {table} WHERE id = ?", (row_id,))
        await db.commit()


async def get_item(item_id: int) -> Optional[dict]:
    row = await _get_row("inventory_items", item_id)
    return _item(row) if row else None


async def create_item(story_id: int, owner_id: Optional[int], fields: dict) -> dict:
    async with get_db() as db:
        item_id, _ = await _add_item(db, story_id, owner_id, **fields)
        await db.commit()
    return await get_item(item_id)


async def update_item(item_id: int, **fields) -> Optional[dict]:
    await _update_row("inventory_items", ("owner_id", "name", "category", "qty", "equipped", "notes"), item_id, fields)
    return await get_item(item_id)


async def delete_item(item_id: int) -> None:
    await _delete_row("inventory_items", item_id)


async def get_clue(clue_id: int) -> Optional[dict]:
    row = await _get_row("clues", clue_id)
    return dict(row) if row else None


async def create_clue(story_id: int, title: str, type: str = "clue", content: str = "",
                      discovered_at: Optional[str] = None) -> dict:
    async with get_db() as db:
        clue_id = await _insert_clue(db, story_id, title, type, content, discovered_at)
        await db.commit()
    return await get_clue(clue_id)


async def update_clue(clue_id: int, **fields) -> Optional[dict]:
    await _update_row("clues", ("title", "type", "content"), clue_id, fields)
    return await get_clue(clue_id)


async def delete_clue(clue_id: int) -> None:
    await _delete_row("clues", clue_id)


async def add_starting_gear(story_id: int, member_id: int, items: list[dict], silver: int) -> None:
    """Give a new character their items and add their silver to the shared purse."""
    if not items and not silver:
        return
    async with get_db() as db:
        for item in items:
            await _add_item(db, story_id, member_id, **item)
        await db.execute("UPDATE threads SET silver = MIN(silver + ?, ?) WHERE id = ?", (silver, MAX_SILVER, story_id))
        await db.commit()


# --- shared inserts ------------------------------------------------------------------

async def _add_item(db: aiosqlite.Connection, story_id: int, owner_id: Optional[int], name: str,
                    category: str = "misc", qty: int = 1, equipped: bool = False, notes: str = "") -> tuple[int, int]:
    """Insert an item, or add to the owner's item of the same name. Returns (item id, quantity added)."""
    rows = await _fetch(db, "SELECT * FROM inventory_items WHERE story_id = ? AND owner_id IS ? ORDER BY id",
                        (story_id, owner_id))
    for row in rows:
        if _key(row["name"]) == _key(name):
            added = max(min(qty, MAX_QTY - row["qty"]), 0)
            await db.execute("UPDATE inventory_items SET qty = qty + ?, equipped = MAX(equipped, ?), "
                             "notes = COALESCE(NULLIF(notes, ''), ?) WHERE id = ?",
                             (added, int(equipped), notes, row["id"]))
            return row["id"], added
    cur = await db.execute("INSERT INTO inventory_items (story_id, owner_id, name, category, qty, equipped, notes) "
                           "VALUES (?, ?, ?, ?, ?, ?, ?)",
                           (story_id, owner_id, name, category, qty, int(equipped), notes))
    return int(cur.lastrowid), qty


async def _insert_clue(db: aiosqlite.Connection, story_id: int, title: str, type: str, content: str,
                       discovered_at: Optional[str]) -> int:
    """`discovered_at` is the in-game time; without one, the real time is stored."""
    cur = await db.execute("INSERT INTO clues (story_id, title, type, content, discovered_at) "
                           "VALUES (?, ?, ?, ?, COALESCE(?, CURRENT_TIMESTAMP))",
                           (story_id, title, type, content, discovered_at or None))
    return int(cur.lastrowid)


# --- applying narrator tags ------------------------------------------------------------

PARTY_WORDS = frozenset({"", "party", "group", "shared", "stash", "all", "everyone", "none",
                         "gruppen", "sällskapet", "alla", "gemensam"})
PLAYER_WORDS = frozenset({"player", "protagonist", "you", "spelaren", "du"})


def _find_owner(members: list, name: str) -> tuple[bool, Optional[int]]:
    """(known, member id): exact name, unambiguous first name, or the protagonist; None = party stash."""
    key = _key(name)
    if key in PARTY_WORDS:
        return True, None
    matches = ([m for m in members if _key(m["name"]) == key]
               or [m for m in members if _key(m["name"]).startswith(f"{key} ")])
    if not matches and key in PLAYER_WORDS:
        matches = [m for m in members if m["role"] == "player"]
    return (True, matches[0]["id"]) if len(matches) == 1 else (False, None)


async def _apply_xp(db: aiosqlite.Connection, story_id: int, amount: int, effects: list, events: list) -> None:
    """Every active member gets the full amount. Lost XP never lowers a level."""
    members = await _fetch(db, "SELECT * FROM party_members WHERE thread_id = ? AND is_active = 1 ORDER BY id",
                           (story_id,))
    if not members:
        return
    events.append({"kind": "xp", "text": f"{amount:+d} XP"})
    for m in members:
        level, floor = m["level"], (m["level"] - 1) * XP_PER_LEVEL
        xp = max(m["xp"] + amount, min(floor, m["xp"]))
        while xp >= xp_to_next(level) and level < MAX_LEVEL:
            level += 1
        gained = level - m["level"]
        hp_max = max(min(m["hp_max"] + gained * hp_gain(m["char_class"]), MAX_HP), m["hp_max"])
        hp = hp_max - m["hp_max"]
        # Leveling up does not revive someone at 0 HP.
        hp_current = m["hp_current"] + hp if m["hp_current"] > 0 else m["hp_current"]
        await db.execute("UPDATE party_members SET xp = ?, level = ?, xp_to_next = ?, hp_max = ?, hp_current = ? "
                         "WHERE id = ?", (xp, level, xp_to_next(level), hp_max, hp_current, m["id"]))
        effects.append({"op": "xp", "id": m["id"], "xp": xp - m["xp"], "levels": gained, "hp": hp})
        if gained:
            events.append({"kind": "level", "text": f"{m['name']} reached level {level}! Max HP +{hp} (now {hp_max})."})


async def _apply_silver(db: aiosqlite.Connection, story_id: int, amount: int, effects: list, events: list) -> None:
    """The purse never goes below zero."""
    before = await _silver(db, story_id)
    after = min(max(before + amount, 0), MAX_SILVER)
    if after == before:
        return
    await db.execute("UPDATE threads SET silver = ? WHERE id = ?", (after, story_id))
    effects.append({"op": "silver", "amount": after - before})
    events.append({"kind": "silver", "text": f"{after - before:+d} silver (now {after})"})


async def _apply_item_add(db: aiosqlite.Connection, story_id: int, op: dict, effects: list, events: list) -> None:
    members = await _fetch(db, "SELECT * FROM party_members WHERE thread_id = ? AND is_active = 1", (story_id,))
    owner, notes = op["owner"], op["notes"]
    if not owner and notes and _find_owner(members, notes)[0]:
        owner, notes = notes, ""  # the model left out the notes field
    known, owner_id = _find_owner(members, owner)
    if not known:
        logger.warning("Story %s: unknown item owner %r, using the party stash", story_id, owner)
    item_id, added = await _add_item(db, story_id, owner_id, op["name"], op["category"], op["qty"], notes=notes)
    if not added:
        return
    effects.append({"op": "item_add", "id": item_id, "qty": added})
    holder = next((m["name"] for m in members if m["id"] == owner_id), "Party")
    events.append({"kind": "item", "text": f"+{added} {op['name']} ({holder})"})


async def _apply_item_use(db: aiosqlite.Connection, story_id: int, op: dict, effects: list, events: list) -> None:
    """Use up items by name, taking from several stacks if needed; an empty stack is removed."""
    items = await _items(db, story_id)
    key = _key(op["name"])
    stacks = [i for i in items if _key(i["name"]) == key]
    if not stacks:  # "torch" and "torches" style differences
        stacks = [i for i in items if _key(i["name"]).rstrip("s") == key.rstrip("s")]
    if not stacks:
        logger.warning("Story %s: ITEM_USE for unknown item %r ignored", story_id, op["name"])
        return
    stacks.sort(key=lambda i: i["equipped"])  # spare ones first
    left = op["qty"]
    for item in stacks:
        used = min(left, item["qty"])
        if used <= 0:
            break
        left -= used
        removed = used == item["qty"]
        if removed:
            await db.execute("DELETE FROM inventory_items WHERE id = ?", (item["id"],))
        else:
            await db.execute("UPDATE inventory_items SET qty = qty - ? WHERE id = ?", (used, item["id"]))
        effects.append({"op": "item_use", "item": item, "qty": used, "removed": removed})
    events.append({"kind": "item", "text": f"\u2212{op['qty'] - left} {stacks[0]['name']}"})


async def _apply_clue(db: aiosqlite.Connection, story_id: int, op: dict, in_game_time: Optional[str],
                      effects: list, events: list) -> None:
    known = await _fetch(db, "SELECT title, content FROM clues WHERE story_id = ?", (story_id,))
    if any(_key(c["title"]) == _key(op["title"]) and _key(c["content"]) == _key(op["content"]) for c in known):
        return  # the model repeated an existing clue
    clue_id = await _insert_clue(db, story_id, op["title"], op["type"], op["content"], in_game_time)
    effects.append({"op": "clue", "id": clue_id})
    events.append({"kind": "clue", "text": f"New {op['type']}: {op['title']}"})


async def apply_ops(story_id: int, message_id: int, ops: list[dict], in_game_time: Optional[str]) -> list[dict]:
    """Apply parsed tags in one transaction and record how to undo them in the reply's turn snapshot.

    Returns the events to show the player: {"kind": "xp"|"level"|"silver"|"item"|"clue", "text": str}.
    """
    effects: list[dict] = []
    events: list[dict] = []
    if not ops:
        return events
    async with get_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        for op in ops:
            if op["op"] == "xp":
                await _apply_xp(db, story_id, op["amount"], effects, events)
            elif op["op"] == "silver":
                await _apply_silver(db, story_id, op["amount"], effects, events)
            elif op["op"] == "item_add":
                await _apply_item_add(db, story_id, op, effects, events)
            elif op["op"] == "item_use":
                await _apply_item_use(db, story_id, op, effects, events)
            elif op["op"] == "clue":
                await _apply_clue(db, story_id, op, in_game_time, effects, events)
        rows = await _fetch(db, "SELECT data FROM turn_snapshots WHERE message_id = ?", (message_id,))
        if not rows:
            raise RuntimeError(f"No turn snapshot for message {message_id}")
        await db.execute("UPDATE turn_snapshots SET data = ? WHERE message_id = ?",
                         (json.dumps({**json.loads(rows[0]["data"]), "campaign": effects}), message_id))
        await db.commit()
    return events


async def undo_effects(db: aiosqlite.Connection, story_id: int, effects: list[dict]) -> None:
    """Reverse recorded effects, newest first (caller commits). Rows removed since then are skipped."""
    for e in reversed(effects):
        if e["op"] == "xp":
            await db.execute(
                "UPDATE party_members SET xp = MAX(xp - ?, 0), level = MAX(level - ?, 1), "
                "xp_to_next = MAX(level - ?, 1) * ?, hp_max = MAX(hp_max - ?, 1), "
                "hp_current = MIN(hp_current, MAX(hp_max - ?, 1)) WHERE id = ? AND thread_id = ?",
                (e["xp"], e["levels"], e["levels"], XP_PER_LEVEL, e["hp"], e["hp"], e["id"], story_id))
        elif e["op"] == "silver":
            await db.execute("UPDATE threads SET silver = MAX(silver - ?, 0) WHERE id = ?", (e["amount"], story_id))
        elif e["op"] == "item_add":
            await db.execute("DELETE FROM inventory_items WHERE id = ? AND story_id = ? AND qty <= ?",
                             (e["id"], story_id, e["qty"]))
            await db.execute("UPDATE inventory_items SET qty = qty - ? WHERE id = ? AND story_id = ?",
                             (e["qty"], e["id"], story_id))
        elif e["op"] == "item_use":
            await _undo_item_use(db, story_id, e)
        elif e["op"] == "clue":
            await db.execute("DELETE FROM clues WHERE id = ? AND story_id = ?", (e["id"], story_id))


async def _undo_item_use(db: aiosqlite.Connection, story_id: int, effect: dict) -> None:
    item = effect["item"]
    if not effect["removed"]:
        await db.execute("UPDATE inventory_items SET qty = qty + ? WHERE id = ? AND story_id = ?",
                         (effect["qty"], item["id"], story_id))
        return
    # The owner may have left the party since; the item then returns to the stash.
    await db.execute(
        "INSERT OR IGNORE INTO inventory_items (id, story_id, owner_id, name, category, qty, equipped, notes) "
        "VALUES (?, ?, (SELECT id FROM party_members WHERE id = ?), ?, ?, ?, ?, ?)",
        (item["id"], story_id, item["owner_id"], item["name"], item["category"], effect["qty"],
         int(item["equipped"]), item["notes"]))


# --- prompt context ------------------------------------------------------------------

MAX_PROMPT_ITEMS = 30        # per list
MAX_PROMPT_CLUES = 25        # newest ones
MAX_PROMPT_NOTES = 80
MAX_PROMPT_CLUE_CHARS = 240


def _short(text: Optional[str], limit: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "\u2026"


def _format_items(items: list[dict]) -> str:
    parts = []
    for i in items[:MAX_PROMPT_ITEMS]:
        notes = _short(i["notes"], MAX_PROMPT_NOTES)
        parts.append(i["name"] + (f" x{i['qty']}" if i["qty"] != 1 else "") + (f" ({notes})" if notes else ""))
    if len(items) > MAX_PROMPT_ITEMS:
        parts.append(f"and {len(items) - MAX_PROMPT_ITEMS} more")
    return ", ".join(parts) or "nothing"


def format_state(state: CampaignState) -> str:
    """Compact silver, inventory and clue summary for the system prompt."""
    lines = [f"- Party silver: {state.silver}"]
    for m in state.members:
        if m.is_active:
            own = [i for i in state.items if i["owner_id"] == m.id]
            lines.append(f"- {m.name} | equipped: {_format_items([i for i in own if i['equipped']])}"
                         f" | carries: {_format_items([i for i in own if not i['equipped']])}")
    lines.append(f"- Party stash: {_format_items([i for i in state.items if i['owner_id'] is None])}")
    if not state.clues:
        return "\n".join([*lines, "- Known clues and documents: none"])
    shown = state.clues[:MAX_PROMPT_CLUES]
    older = len(state.clues) - len(shown)
    lines.append("- Known clues and documents, newest first" + (f" ({older} older not shown)" if older else "") + ":")
    for c in shown:
        content = _short(c["content"], MAX_PROMPT_CLUE_CHARS)
        lines.append(f"  - {c['title']} ({c['type']})" + (f": {content}" if content else ""))
    return "\n".join(lines)
