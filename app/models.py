"""Data access helpers for settings and users."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Optional

from .database import get_db

BOOLEAN_SETTINGS = (
    "status_bar_enabled",
    "d20_enabled",
    "image_generation_enabled",
    "token_counter_enabled",
)


@dataclass
class User:
    id: int
    username: str
    password_hash: str
    totp_secret: str
    created_at: str


# --- system_settings -------------------------------------------------------

async def get_setting(key: str, default: Optional[str] = None) -> Optional[str]:
    async with get_db() as db:
        cur = await db.execute("SELECT value FROM system_settings WHERE key = ?", (key,))
        row = await cur.fetchone()
    return row["value"] if row else default


async def get_all_settings() -> dict[str, str]:
    async with get_db() as db:
        cur = await db.execute("SELECT key, value FROM system_settings")
        rows = await cur.fetchall()
    return {r["key"]: r["value"] for r in rows}


async def set_settings(values: dict[str, str]) -> None:
    """Upsert several settings in a single transaction."""
    async with get_db() as db:
        await db.executemany(
            "INSERT INTO system_settings (key, value, updated_at) VALUES (?, ?, CURRENT_TIMESTAMP) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = CURRENT_TIMESTAMP",
            list(values.items()),
        )
        await db.commit()


async def is_setup_completed() -> bool:
    return (await get_setting("setup_completed", "false")) == "true"


# --- users -----------------------------------------------------------------

async def count_users() -> int:
    async with get_db() as db:
        cur = await db.execute("SELECT COUNT(*) AS n FROM users")
        row = await cur.fetchone()
    return int(row["n"])


async def create_user(username: str, password_hash: str, totp_secret: str) -> int:
    async with get_db() as db:
        cur = await db.execute(
            "INSERT INTO users (username, password_hash, totp_secret, created_at) "
            "VALUES (?, ?, ?, CURRENT_TIMESTAMP)",
            (username, password_hash, totp_secret),
        )
        await db.commit()
        return int(cur.lastrowid)


async def _fetch_user(query: str, param) -> Optional[User]:
    async with get_db() as db:
        cur = await db.execute(query, (param,))
        row = await cur.fetchone()
    return User(**dict(row)) if row else None


async def get_user_by_username(username: str) -> Optional[User]:
    return await _fetch_user("SELECT * FROM users WHERE username = ?", username)


async def get_user_by_id(user_id: int) -> Optional[User]:
    return await _fetch_user("SELECT * FROM users WHERE id = ?", user_id)


# --- threads ---------------------------------------------------------------

THREAD_COLUMNS = ('id, user_id, title, current_location, "current_time", current_weather, '
                  'created_at, updated_at, mode, silver')


@dataclass
class Thread:
    id: int
    user_id: int
    title: str
    current_location: Optional[str]
    current_time: Optional[str]
    current_weather: Optional[str]
    created_at: str
    updated_at: str
    mode: str = "narrative"  # 'narrative' | 'party_rpg'
    silver: int = 20  # shared party purse

    def status(self) -> dict[str, str]:
        return {"location": self.current_location or "", "time": self.current_time or "",
                "weather": self.current_weather or ""}


@dataclass
class Message:
    id: int
    thread_id: int
    role: str
    content: str
    raw_content: Optional[str]
    created_at: str
    image_path: Optional[str] = None  # scene illustration, relative to IMAGES_DIR

    @property
    def image_url(self) -> Optional[str]:
        return f"/static/images/{self.image_path}" if self.image_path else None

    def to_dict(self) -> dict:
        return {"id": self.id, "role": self.role, "content": self.content,
                "created_at": self.created_at, "image_url": self.image_url}


async def list_threads(user_id: int) -> list[Thread]:
    async with get_db() as db:
        cur = await db.execute(
            f"SELECT {THREAD_COLUMNS} FROM threads WHERE user_id = ? ORDER BY updated_at DESC, id DESC",
            (user_id,),
        )
        rows = await cur.fetchall()
    return [Thread(**dict(r)) for r in rows]


async def get_thread(thread_id: int, user_id: int) -> Optional[Thread]:
    """Fetch a thread only if it belongs to the given user."""
    async with get_db() as db:
        cur = await db.execute(
            f"SELECT {THREAD_COLUMNS} FROM threads WHERE id = ? AND user_id = ?", (thread_id, user_id)
        )
        row = await cur.fetchone()
    return Thread(**dict(row)) if row else None


async def create_thread(user_id: int, title: Optional[str] = None, mode: str = "narrative") -> Thread:
    async with get_db() as db:
        if title:
            cur = await db.execute("INSERT INTO threads (user_id, title, mode) VALUES (?, ?, ?)",
                                   (user_id, title, mode))
        else:
            cur = await db.execute("INSERT INTO threads (user_id, mode) VALUES (?, ?)", (user_id, mode))
        await db.commit()
        thread_id = int(cur.lastrowid)
    return await get_thread(thread_id, user_id)


async def get_or_create_default_thread(user_id: int) -> Thread:
    threads = await list_threads(user_id)
    return threads[0] if threads else await create_thread(user_id)


async def update_thread_status(thread_id: int, status: dict[str, str]) -> None:
    """Apply any provided status fields and bump updated_at."""
    columns = {"location": "current_location", "time": '"current_time"', "weather": "current_weather"}
    sets, params = ["updated_at = CURRENT_TIMESTAMP"], []
    for key, column in columns.items():
        if status.get(key):
            sets.append(f"{column} = ?")
            params.append(status[key])
    async with get_db() as db:
        await db.execute(f"UPDATE threads SET {', '.join(sets)} WHERE id = ?", (*params, thread_id))
        await db.commit()


# --- party members (party_rpg mode) ----------------------------------------

# Columns that update_party_member may change; also guards the dynamic SQL below.
PARTY_MEMBER_FIELDS = (
    "lore_entry_id", "name", "role", "char_class", "race", "level", "hp_current", "hp_max", "ac",
    "attributes_json", "personality", "backstory", "secrets_or_goals", "appearance_tags",
    "portrait_path", "is_active", "xp", "xp_to_next",
)


@dataclass
class PartyMember:
    id: int
    thread_id: int
    lore_entry_id: Optional[int]
    name: str
    role: str
    char_class: Optional[str]
    race: Optional[str]
    level: int
    hp_current: int
    hp_max: int
    ac: int
    attributes_json: str  # JSON object with ability scores, e.g. {"str": 10, "dex": 14}
    personality: Optional[str]
    backstory: Optional[str]
    secrets_or_goals: Optional[str]
    appearance_tags: Optional[str]
    portrait_path: Optional[str]
    is_active: bool
    created_at: str
    xp: int = 0  # total XP; reaching xp_to_next raises the level
    xp_to_next: int = 100


def _party_member(row) -> PartyMember:
    return PartyMember(**{**dict(row), "is_active": bool(row["is_active"])})


async def list_party_members(thread_id: int, active_only: bool = True) -> list[PartyMember]:
    query = "SELECT * FROM party_members WHERE thread_id = ?"
    if active_only:
        query += " AND is_active = 1"
    async with get_db() as db:
        cur = await db.execute(f"{query} ORDER BY id", (thread_id,))
        rows = await cur.fetchall()
    return [_party_member(r) for r in rows]


async def get_party_member(member_id: int) -> Optional[PartyMember]:
    async with get_db() as db:
        cur = await db.execute("SELECT * FROM party_members WHERE id = ?", (member_id,))
        row = await cur.fetchone()
    return _party_member(row) if row else None


async def create_party_member(thread_id: int, name: str, role: str = "companion",
                              lore_entry_id: Optional[int] = None, char_class: Optional[str] = None,
                              race: Optional[str] = None, level: int = 1, hp_current: int = 10,
                              hp_max: int = 10, ac: int = 10, attributes_json: str = "{}",
                              personality: Optional[str] = None, backstory: Optional[str] = None,
                              secrets_or_goals: Optional[str] = None, appearance_tags: Optional[str] = None,
                              portrait_path: Optional[str] = None, is_active: bool = True) -> PartyMember:
    async with get_db() as db:
        cur = await db.execute(
            "INSERT INTO party_members (thread_id, lore_entry_id, name, role, char_class, race, level, "
            "hp_current, hp_max, ac, attributes_json, personality, backstory, secrets_or_goals, "
            "appearance_tags, portrait_path, is_active) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (thread_id, lore_entry_id, name, role, char_class, race, level, hp_current, hp_max, ac,
             attributes_json, personality, backstory, secrets_or_goals, appearance_tags, portrait_path, is_active),
        )
        await db.commit()
        member_id = int(cur.lastrowid)
    return await get_party_member(member_id)


async def update_party_member(member_id: int, **fields) -> Optional[PartyMember]:
    """Update only the given PARTY_MEMBER_FIELDS; None is stored as NULL. Unknown fields raise ValueError."""
    unknown = set(fields) - set(PARTY_MEMBER_FIELDS)
    if unknown:
        raise ValueError(f"Unknown party member fields: {', '.join(sorted(unknown))}")
    if fields:
        sets = ", ".join(f"{column} = ?" for column in fields)
        async with get_db() as db:
            await db.execute(f"UPDATE party_members SET {sets} WHERE id = ?", (*fields.values(), member_id))
            await db.commit()
    return await get_party_member(member_id)


async def delete_party_member(member_id: int) -> None:
    """Delete a member; their items fall back to the party stash (owner_id becomes NULL), unequipped."""
    async with get_db() as db:
        await db.execute("UPDATE inventory_items SET equipped = 0 WHERE owner_id = ?", (member_id,))
        await db.execute("DELETE FROM party_members WHERE id = ?", (member_id,))
        await db.commit()


# --- world maps (party_rpg mode) -------------------------------------------

@dataclass
class WorldMap:
    id: int
    thread_id: int
    name: str
    scale: str
    tone: Optional[str]
    pitch: Optional[str]
    summary: Optional[str]
    map_prompt: Optional[str]
    image_path: Optional[str]  # relative to IMAGES_DIR
    pins_json: str  # JSON list of {"name", "short_desc", "x", "y", "lore_entry_id"}; x/y in percent
    created_at: str

    @property
    def image_url(self) -> Optional[str]:
        return f"/static/images/{self.image_path}" if self.image_path else None


async def get_world_map(thread_id: int) -> Optional[WorldMap]:
    async with get_db() as db:
        cur = await db.execute("SELECT * FROM world_maps WHERE thread_id = ?", (thread_id,))
        row = await cur.fetchone()
    return WorldMap(**dict(row)) if row else None


async def upsert_world_map(thread_id: int, name: str, scale: str = "medium", tone: Optional[str] = None,
                           pitch: Optional[str] = None, summary: Optional[str] = None,
                           map_prompt: Optional[str] = None, image_path: Optional[str] = None,
                           pins_json: str = "[]") -> WorldMap:
    """Create the thread's world map, or replace every field of the existing one."""
    async with get_db() as db:
        await db.execute(
            "INSERT INTO world_maps (thread_id, name, scale, tone, pitch, summary, map_prompt, image_path, pins_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(thread_id) DO UPDATE SET name = excluded.name, scale = excluded.scale, "
            "tone = excluded.tone, pitch = excluded.pitch, summary = excluded.summary, "
            "map_prompt = excluded.map_prompt, image_path = excluded.image_path, pins_json = excluded.pins_json, "
            "created_at = CURRENT_TIMESTAMP",
            (thread_id, name, scale, tone, pitch, summary, map_prompt, image_path, pins_json),
        )
        await db.commit()
    return await get_world_map(thread_id)


# --- messages --------------------------------------------------------------

async def list_messages(thread_id: int, limit: Optional[int] = None) -> list[Message]:
    """Return messages in chronological order; with a limit, only the most recent ones."""
    async with get_db() as db:
        if limit:
            cur = await db.execute(
                "SELECT * FROM (SELECT * FROM messages WHERE thread_id = ? ORDER BY id DESC LIMIT ?) "
                "ORDER BY id ASC", (thread_id, limit))
        else:
            cur = await db.execute("SELECT * FROM messages WHERE thread_id = ? ORDER BY id ASC", (thread_id,))
        rows = await cur.fetchall()
    return [Message(**dict(r)) for r in rows]


async def add_exchange(thread_id: int, user_text: str, reply_text: str, raw_reply: str) -> tuple[Message, Message]:
    """Persist a user message and the assistant reply atomically."""
    async with get_db() as db:
        cur = await db.execute("INSERT INTO messages (thread_id, role, content, raw_content) VALUES (?, 'user', ?, ?)",
                               (thread_id, user_text, user_text))
        user_id = cur.lastrowid
        cur = await db.execute("INSERT INTO messages (thread_id, role, content, raw_content) VALUES (?, 'assistant', ?, ?)",
                               (thread_id, reply_text, raw_reply))
        reply_id = cur.lastrowid
        await db.commit()
        cur = await db.execute("SELECT * FROM messages WHERE id IN (?, ?) ORDER BY id", (user_id, reply_id))
        rows = await cur.fetchall()
    return Message(**dict(rows[0])), Message(**dict(rows[1]))


async def add_message(thread_id: int, role: str, content: str, raw_content: Optional[str] = None) -> Message:
    async with get_db() as db:
        cur = await db.execute("INSERT INTO messages (thread_id, role, content, raw_content) VALUES (?, ?, ?, ?)",
                               (thread_id, role, content, raw_content if raw_content is not None else content))
        await db.commit()
        cur = await db.execute("SELECT * FROM messages WHERE id = ?", (cur.lastrowid,))
        row = await cur.fetchone()
    return Message(**dict(row))


async def get_last_exchange(thread_id: int) -> tuple[Optional[Message], Optional[Message]]:
    """Return (user, assistant) for the latest turn, or (None, None) if the thread does not end in one."""
    async with get_db() as db:
        cur = await db.execute("SELECT * FROM messages WHERE thread_id = ? AND role IN ('user', 'assistant') "
                               "ORDER BY id DESC LIMIT 2", (thread_id,))
        rows = [Message(**dict(r)) for r in await cur.fetchall()]
    if len(rows) == 2 and rows[0].role == "assistant" and rows[1].role == "user":
        return rows[1], rows[0]
    return None, None


# --- turn snapshots ----------------------------------------------------------

async def save_turn_snapshot(message_id: int, thread_id: int, data: dict) -> None:
    async with get_db() as db:
        await db.execute("INSERT OR REPLACE INTO turn_snapshots (message_id, thread_id, data) VALUES (?, ?, ?)",
                         (message_id, thread_id, json.dumps(data)))
        await db.commit()


async def get_turn_snapshot(message_id: int) -> Optional[dict]:
    async with get_db() as db:
        cur = await db.execute("SELECT data FROM turn_snapshots WHERE message_id = ?", (message_id,))
        row = await cur.fetchone()
    return json.loads(row["data"]) if row else None


async def get_message_for_user(message_id: int, user_id: int) -> Optional[Message]:
    """Fetch a message only if its thread belongs to the given user."""
    async with get_db() as db:
        cur = await db.execute("SELECT m.* FROM messages m JOIN threads t ON t.id = m.thread_id "
                               "WHERE m.id = ? AND t.user_id = ?", (message_id, user_id))
        row = await cur.fetchone()
    return Message(**dict(row)) if row else None


async def update_message_content(message_id: int, content: str, raw_content: str) -> Optional[Message]:
    """Overwrite a message's visible text (and raw text) in place, without touching thread state."""
    async with get_db() as db:
        await db.execute("UPDATE messages SET content = ?, raw_content = ? WHERE id = ?",
                         (content, raw_content, message_id))
        await db.commit()
        cur = await db.execute("SELECT * FROM messages WHERE id = ?", (message_id,))
        row = await cur.fetchone()
    return Message(**dict(row)) if row else None


async def set_message_image(message_id: int, image_path: str) -> Optional[str]:
    """Attach a scene illustration to a message; returns the previous image path (if any)."""
    async with get_db() as db:
        cur = await db.execute("SELECT image_path FROM messages WHERE id = ?", (message_id,))
        row = await cur.fetchone()
        await db.execute("UPDATE messages SET image_path = ? WHERE id = ?", (image_path, message_id))
        await db.commit()
    return row["image_path"] if row else None


async def rewind_turn(thread_id: int, message_ids: list[int], snapshot: Optional[dict]) -> list[str]:
    """Atomically delete the given messages and, if a snapshot exists, restore status, ledger, party HP
    and the campaign state (XP, silver, items, clues).

    Returns the image paths attached to the deleted messages so the caller can remove the files.
    """
    from . import campaign, ledger  # local import: sibling data modules

    async with get_db() as db:
        placeholders = ",".join("?" * len(message_ids))
        cur = await db.execute(f"SELECT image_path FROM messages WHERE thread_id = ? AND id IN ({placeholders}) "
                               "AND image_path IS NOT NULL", (thread_id, *message_ids))
        image_paths = [r["image_path"] for r in await cur.fetchall()]
        await db.execute(f"DELETE FROM messages WHERE thread_id = ? AND id IN ({placeholders})",
                         (thread_id, *message_ids))
        if snapshot:
            status = snapshot.get("status", {})
            await db.execute('UPDATE threads SET current_location = ?, "current_time" = ?, current_weather = ?, '
                             "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                             (status.get("location") or None, status.get("time") or None,
                              status.get("weather") or None, thread_id))
            await ledger.restore_snapshot(db, thread_id, snapshot)
            # Before the HP below: undoing a level-up lowers hp_max again.
            await campaign.undo_effects(db, thread_id, snapshot.get("campaign", []))
            # Snapshots from before party support have no "party" key. hp_max may have been lowered since.
            for member in snapshot.get("party", []):
                await db.execute("UPDATE party_members SET hp_current = MIN(?, hp_max) WHERE id = ? AND thread_id = ?",
                                 (member["hp_current"], member["id"], thread_id))
        await db.commit()
    return image_paths


# --- lore (Codex) ----------------------------------------------------------

# Suggestions offered in the Codex category datalist; any free-text category is accepted.
DEFAULT_LORE_CATEGORIES = ("character", "location", "item", "faction")
MAX_CATEGORY_LENGTH = 40


@dataclass
class LoreImage:
    id: int
    entry_id: int
    prompt_used: str
    file_path: str
    created_at: str

    @property
    def url(self) -> str:
        return f"/static/images/{self.file_path}"

    def to_dict(self) -> dict:
        return {"id": self.id, "entry_id": self.entry_id, "prompt_used": self.prompt_used,
                "url": self.url, "created_at": self.created_at}


@dataclass
class LoreEntry:
    id: int
    category: str
    name: str
    short_desc: Optional[str]
    visual_prompt_base: Optional[str]
    created_at: str
    updated_at: str
    image_count: int = 0
    latest_image: Optional[str] = None  # relative file_path of the newest image
    keywords: Optional[str] = None  # comma-separated aliases for chat-context matching
    long_desc: Optional[str] = None  # detailed description, preferred in the chat context
    thread_id: Optional[int] = None  # owning campaign; None = global entry

    @property
    def context_desc(self) -> str:
        """Description sent to the narrator: long_desc when filled in, otherwise short_desc."""
        return (self.long_desc or "").strip() or (self.short_desc or "").strip()

    @property
    def thumbnail_url(self) -> Optional[str]:
        return f"/static/images/{self.latest_image}" if self.latest_image else None

    @property
    def keyword_list(self) -> list[str]:
        return [k.strip() for k in (self.keywords or "").split(",") if k.strip()]

    def to_dict(self) -> dict:
        return {"id": self.id, "category": self.category, "name": self.name,
                "short_desc": self.short_desc or "", "visual_prompt_base": self.visual_prompt_base or "",
                "keywords": self.keywords or "", "long_desc": self.long_desc or "", "thread_id": self.thread_id,
                "image_count": self.image_count, "thumbnail_url": self.thumbnail_url,
                "created_at": self.created_at, "updated_at": self.updated_at}


LORE_SELECT = (
    "SELECT e.*, "
    "(SELECT COUNT(*) FROM lore_images i WHERE i.entry_id = e.id) AS image_count, "
    "(SELECT i.file_path FROM lore_images i WHERE i.entry_id = e.id ORDER BY i.id DESC LIMIT 1) AS latest_image "
    "FROM lore_entries e"
)


def _lore_scope(thread_id: Optional[int], include_global: bool) -> tuple[str, tuple]:
    """SQL condition and parameters for a thread's entries; without a thread, every entry matches."""
    if thread_id is None:
        return "1 = 1", ()
    if include_global:
        return "(thread_id = ? OR thread_id IS NULL)", (thread_id,)
    return "thread_id = ?", (thread_id,)


async def list_lore_entries(category: Optional[str] = None, thread_id: Optional[int] = None,
                            include_global: bool = True) -> list[LoreEntry]:
    scope, params = _lore_scope(thread_id, include_global)
    async with get_db() as db:
        if category:
            cur = await db.execute(f"{LORE_SELECT} WHERE {scope} AND e.category = ? ORDER BY e.name COLLATE NOCASE",
                                   (*params, category))
        else:
            cur = await db.execute(f"{LORE_SELECT} WHERE {scope} ORDER BY e.category, e.name COLLATE NOCASE", params)
        rows = await cur.fetchall()
    return [LoreEntry(**dict(r)) for r in rows]


async def list_lore_categories(thread_id: Optional[int] = None, include_global: bool = True) -> list[str]:
    """Distinct categories currently present in the Codex, alphabetically."""
    scope, params = _lore_scope(thread_id, include_global)
    async with get_db() as db:
        cur = await db.execute(f"SELECT DISTINCT category FROM lore_entries WHERE {scope} "
                               "ORDER BY category COLLATE NOCASE", params)
        rows = await cur.fetchall()
    return [r[0] for r in rows]


async def get_lore_entry(entry_id: int) -> Optional[LoreEntry]:
    async with get_db() as db:
        cur = await db.execute(f"{LORE_SELECT} WHERE e.id = ?", (entry_id,))
        row = await cur.fetchone()
    return LoreEntry(**dict(row)) if row else None


async def find_lore_entry_by_name(name: Optional[str], category: Optional[str] = None,
                                  thread_id: Optional[int] = None,
                                  include_global: bool = True) -> Optional[LoreEntry]:
    """Case-insensitive exact name match (Unicode-aware, so 'café north' matches 'Café North').

    With a thread, its own entry wins over a global one with the same name.
    """
    needle = (name or "").strip().casefold()
    if not needle:
        return None
    entries = await list_lore_entries(category, thread_id, include_global)
    if thread_id is not None:
        entries.sort(key=lambda e: e.thread_id is None)
    for entry in entries:
        if entry.name.strip().casefold() == needle:
            return entry
    return None


async def create_lore_entry(category: str, name: str, short_desc: str, visual_prompt_base: str,
                            keywords: str = "", long_desc: str = "",
                            thread_id: Optional[int] = None) -> LoreEntry:
    async with get_db() as db:
        cur = await db.execute(
            "INSERT INTO lore_entries (category, name, short_desc, visual_prompt_base, keywords, long_desc, thread_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (category, name, short_desc, visual_prompt_base, keywords, long_desc, thread_id),
        )
        await db.commit()
        entry_id = int(cur.lastrowid)
    return await get_lore_entry(entry_id)


async def update_lore_entry(entry_id: int, category: str, name: str, short_desc: str,
                            visual_prompt_base: str, keywords: Optional[str] = None,
                            long_desc: Optional[str] = None,
                            thread_id: Optional[int] = None) -> Optional[LoreEntry]:
    """Update an entry; `keywords`/`long_desc`/`thread_id` set to None leave the stored values unchanged."""
    async with get_db() as db:
        await db.execute(
            "UPDATE lore_entries SET category = ?, name = ?, short_desc = ?, visual_prompt_base = ?, "
            "keywords = COALESCE(?, keywords), long_desc = COALESCE(?, long_desc), "
            "thread_id = COALESCE(?, thread_id), updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (category, name, short_desc, visual_prompt_base, keywords, long_desc, thread_id, entry_id),
        )
        await db.commit()
    return await get_lore_entry(entry_id)


async def delete_lore_entry(entry_id: int) -> list[str]:
    """Delete an entry (images cascade) and return the image file paths that were attached."""
    async with get_db() as db:
        cur = await db.execute("SELECT file_path FROM lore_images WHERE entry_id = ?", (entry_id,))
        paths = [r["file_path"] for r in await cur.fetchall()]
        await db.execute("DELETE FROM lore_entries WHERE id = ?", (entry_id,))
        await db.commit()
    return paths


async def list_lore_images(entry_id: int) -> list[LoreImage]:
    async with get_db() as db:
        cur = await db.execute("SELECT * FROM lore_images WHERE entry_id = ? ORDER BY id DESC", (entry_id,))
        rows = await cur.fetchall()
    return [LoreImage(**dict(r)) for r in rows]


async def add_lore_image(entry_id: int, prompt_used: str, file_path: str) -> LoreImage:
    async with get_db() as db:
        cur = await db.execute(
            "INSERT INTO lore_images (entry_id, prompt_used, file_path) VALUES (?, ?, ?)",
            (entry_id, prompt_used, file_path),
        )
        await db.execute("UPDATE lore_entries SET updated_at = CURRENT_TIMESTAMP WHERE id = ?", (entry_id,))
        await db.commit()
        cur = await db.execute("SELECT * FROM lore_images WHERE id = ?", (cur.lastrowid,))
        row = await cur.fetchone()
    return LoreImage(**dict(row))
