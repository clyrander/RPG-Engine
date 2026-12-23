"""SQLite persistence layer built on aiosqlite (raw SQL)."""

from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

import aiosqlite

logger = logging.getLogger("clyrander.database")

DATA_DIR = Path(os.getenv("DATA_DIR", Path(__file__).resolve().parent.parent / "data"))
DB_PATH = DATA_DIR / "database.db"
# Generated images live on the persistent data volume and are served under /static/images/.
IMAGES_DIR = DATA_DIR / "images"

DEFAULT_SETTINGS: dict[str, str] = {
    "setup_completed": "false",
    "llm_provider": "openrouter",
    "llm_api_key": "",
    "llm_base_url": "https://openrouter.ai/api/v1",
    "llm_model": "deepseek/deepseek-chat",
    "status_bar_enabled": "true",
    "d20_enabled": "true",
    "image_generation_enabled": "true",
    "token_counter_enabled": "false",
    # Empty means "use the built-in default from app/system_prompt.py".
    "system_prompt": "",
    "llm_temperature": "0.8",
    "llm_max_tokens": "1200",
    "llm_history_limit": "40",
    # Story reader font family: sans | serif | mono.
    "reader_font": "sans",
    # Image generation (Codex). Provider: together | fal | comfyui | disabled.
    "image_provider": "disabled",
    "image_api_key": "",
    "image_model": "black-forest-labs/FLUX.1-schnell",
    "comfyui_base_url": "",
    "comfyui_workflow_path": "",
}

SEED_LORE: list[tuple[str, str, str, str]] = []

SCHEMA = """
CREATE TABLE IF NOT EXISTS system_settings (
    key TEXT PRIMARY KEY,
    value TEXT,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    totp_secret TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
-- Note: "current_time" collides with the SQLite CURRENT_TIME keyword and must always be quoted.
CREATE TABLE IF NOT EXISTS threads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    title TEXT DEFAULT 'New Story',
    current_location TEXT DEFAULT NULL,
    "current_time" TEXT DEFAULT NULL,
    current_weather TEXT DEFAULT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    mode TEXT DEFAULT 'narrative',  -- 'narrative' | 'party_rpg'
    silver INTEGER NOT NULL DEFAULT 20,  -- shared party purse
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_threads_user ON threads(user_id, updated_at);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id INTEGER NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'system')),
    content TEXT NOT NULL,
    raw_content TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    image_path TEXT DEFAULT NULL,  -- scene illustration, relative to IMAGES_DIR
    FOREIGN KEY (thread_id) REFERENCES threads(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_messages_thread ON messages(thread_id, id);
CREATE TABLE IF NOT EXISTS lore_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    category TEXT NOT NULL,
    name TEXT NOT NULL,
    short_desc TEXT,
    visual_prompt_base TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    keywords TEXT DEFAULT '',
    long_desc TEXT DEFAULT '',
    thread_id INTEGER NULL REFERENCES threads(id) ON DELETE CASCADE  -- NULL = global entry
);
CREATE INDEX IF NOT EXISTS idx_lore_entries_category ON lore_entries(category, name);
CREATE TABLE IF NOT EXISTS lore_images (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entry_id INTEGER NOT NULL,
    prompt_used TEXT NOT NULL,
    file_path TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (entry_id) REFERENCES lore_entries(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_lore_images_entry ON lore_images(entry_id, id);
CREATE TABLE IF NOT EXISTS ledger_accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    currency TEXT NOT NULL,
    balance REAL NOT NULL DEFAULT 0.0,
    annual_yield_pct REAL DEFAULT 0.0,
    daily_cashflow REAL DEFAULT 0.0,
    is_primary BOOLEAN DEFAULT 0,
    FOREIGN KEY (thread_id) REFERENCES threads(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_ledger_accounts_thread ON ledger_accounts(thread_id, name);
CREATE TABLE IF NOT EXISTS ledger_transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL,
    amount REAL NOT NULL,
    currency TEXT NOT NULL,
    tx_type TEXT NOT NULL,  -- 'one_off', 'recurring_adjust', 'yield', 'burn'
    description TEXT NOT NULL,
    in_game_date TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (account_id) REFERENCES ledger_accounts(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_ledger_transactions_account ON ledger_transactions(account_id, id);
-- Pre-turn state (status + ledger) keyed by the assistant reply, so the turn can be undone
-- when the reply is regenerated or the user message is edited.
CREATE TABLE IF NOT EXISTS turn_snapshots (
    message_id INTEGER PRIMARY KEY,
    thread_id INTEGER NOT NULL,
    data TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (message_id) REFERENCES messages(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS party_members (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id INTEGER NOT NULL,
    lore_entry_id INTEGER DEFAULT NULL,
    name TEXT NOT NULL,
    role TEXT DEFAULT 'companion',
    char_class TEXT,
    race TEXT,
    level INTEGER DEFAULT 1,
    hp_current INTEGER DEFAULT 10,
    hp_max INTEGER DEFAULT 10,
    ac INTEGER DEFAULT 10,
    attributes_json TEXT DEFAULT '{}',
    personality TEXT,
    backstory TEXT,
    secrets_or_goals TEXT,
    appearance_tags TEXT,
    portrait_path TEXT,
    is_active BOOLEAN DEFAULT 1,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    xp INTEGER NOT NULL DEFAULT 0,
    xp_to_next INTEGER NOT NULL DEFAULT 100,
    FOREIGN KEY (thread_id) REFERENCES threads(id) ON DELETE CASCADE,
    FOREIGN KEY (lore_entry_id) REFERENCES lore_entries(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS idx_party_members_thread ON party_members(thread_id, id);
-- up_to_message_id is the last message covered by the summary (no FK: messages may be rewound).
CREATE TABLE IF NOT EXISTS thread_summaries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id INTEGER NOT NULL,
    up_to_message_id INTEGER NOT NULL,
    summary TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (thread_id) REFERENCES threads(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_thread_summaries_thread ON thread_summaries(thread_id, up_to_message_id);
-- One generated world per party_rpg thread; UNIQUE lets a new world replace the old one.
CREATE TABLE IF NOT EXISTS world_maps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id INTEGER NOT NULL UNIQUE,
    name TEXT NOT NULL,
    scale TEXT DEFAULT 'medium',  -- 'small' | 'medium' | 'large' | 'gargantuan'
    tone TEXT,
    pitch TEXT,
    summary TEXT,
    map_prompt TEXT,
    image_path TEXT,  -- relative to IMAGES_DIR
    pins_json TEXT DEFAULT '[]',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (thread_id) REFERENCES threads(id) ON DELETE CASCADE
);
-- story_id refers to threads. owner_id NULL = shared party stash, which also inherits the items
-- of a removed party member.
CREATE TABLE IF NOT EXISTS inventory_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    story_id INTEGER NOT NULL,
    owner_id INTEGER DEFAULT NULL,
    name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'misc',  -- 'weapon' | 'armor' | 'consumable' | 'misc' | 'valuable'
    qty INTEGER NOT NULL DEFAULT 1,
    equipped BOOLEAN NOT NULL DEFAULT 0,
    notes TEXT DEFAULT '',
    FOREIGN KEY (story_id) REFERENCES threads(id) ON DELETE CASCADE,
    FOREIGN KEY (owner_id) REFERENCES party_members(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS idx_inventory_items_story ON inventory_items(story_id, owner_id);
CREATE TABLE IF NOT EXISTS clues (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    story_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    type TEXT NOT NULL DEFAULT 'clue',  -- 'clue' | 'document' | 'letter' | 'rumor'
    content TEXT NOT NULL DEFAULT '',
    discovered_at TEXT DEFAULT CURRENT_TIMESTAMP,  -- in-game time when known
    FOREIGN KEY (story_id) REFERENCES threads(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_clues_story ON clues(story_id, id);
"""

# Columns that may be missing from ledger tables created by earlier development builds.
# ADD COLUMN never rebuilds the table, so existing ids and foreign keys stay intact.
LEDGER_COLUMN_MIGRATIONS: dict[str, list[tuple[str, str]]] = {
    "ledger_accounts": [
        ("balance", "REAL NOT NULL DEFAULT 0.0"),
        ("annual_yield_pct", "REAL DEFAULT 0.0"),
        ("daily_cashflow", "REAL DEFAULT 0.0"),
        ("is_primary", "BOOLEAN DEFAULT 0"),
    ],
    "ledger_transactions": [
        ("in_game_date", "TEXT"),
        # SQLite forbids non-constant defaults on ADD COLUMN, so no CURRENT_TIMESTAMP here.
        ("created_at", "TIMESTAMP"),
    ],
    # Not ledger-related, but uses the same idempotent ADD COLUMN migration.
    "messages": [
        ("image_path", "TEXT DEFAULT NULL"),
    ],
    # Comma-separated aliases used to pull Codex entries into the chat context.
    # Runs after _migrate_free_text_categories, so a rebuilt legacy table also gets it.
    "lore_entries": [
        ("keywords", "TEXT DEFAULT ''"),
        # Optional detailed description; preferred over short_desc in the chat context.
        ("long_desc", "TEXT DEFAULT ''"),
        # Owning campaign; existing entries get NULL and stay global.
        ("thread_id", "INTEGER NULL REFERENCES threads(id) ON DELETE CASCADE"),
    ],
    # Play mode: 'narrative' | 'party_rpg'. Existing threads become 'narrative'.
    "threads": [
        ("mode", "TEXT DEFAULT 'narrative'"),
        ("silver", "INTEGER NOT NULL DEFAULT 20"),
    ],
    "party_members": [
        ("level", "INTEGER DEFAULT 1"),
        ("xp", "INTEGER NOT NULL DEFAULT 0"),
        ("xp_to_next", "INTEGER NOT NULL DEFAULT 100"),
    ],
}


@asynccontextmanager
async def get_db() -> AsyncIterator[aiosqlite.Connection]:
    """Yield a connection with row access by column name."""
    db = await aiosqlite.connect(DB_PATH)
    db.row_factory = aiosqlite.Row
    await db.execute("PRAGMA foreign_keys = ON")
    try:
        yield db
    finally:
        await db.close()


async def _seed_lore(db: aiosqlite.Connection) -> None:
    """Insert the initial Codex entries once; deleting them later does not re-seed."""
    cur = await db.execute("SELECT value FROM system_settings WHERE key = 'lore_seeded'")
    if await cur.fetchone():
        return
    cur = await db.execute("SELECT COUNT(*) FROM lore_entries")
    if (await cur.fetchone())[0] == 0:
        await db.executemany(
            "INSERT INTO lore_entries (category, name, short_desc, visual_prompt_base) VALUES (?, ?, ?, ?)",
            SEED_LORE,
        )
        logger.info("Seeded %d initial lore entries", len(SEED_LORE))
    await db.execute("INSERT INTO system_settings (key, value) VALUES ('lore_seeded', 'true')")


async def _migrate_free_text_categories(db: aiosqlite.Connection) -> None:
    """Drop the legacy CHECK constraint on lore_entries.category so custom categories are allowed.

    SQLite cannot alter constraints in place, so the table is rebuilt (ids are preserved,
    which keeps lore_images foreign keys valid).
    """
    cur = await db.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'lore_entries'")
    row = await cur.fetchone()
    if not row or "CHECK" not in (row[0] or "").upper():
        return
    await db.execute("PRAGMA foreign_keys = OFF")
    await db.executescript("""
        BEGIN;
        CREATE TABLE lore_entries_new (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            category TEXT NOT NULL,
            name TEXT NOT NULL,
            short_desc TEXT,
            visual_prompt_base TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        INSERT INTO lore_entries_new (id, category, name, short_desc, visual_prompt_base, created_at, updated_at)
            SELECT id, category, name, short_desc, visual_prompt_base, created_at, updated_at FROM lore_entries;
        DROP TABLE lore_entries;
        ALTER TABLE lore_entries_new RENAME TO lore_entries;
        CREATE INDEX IF NOT EXISTS idx_lore_entries_category ON lore_entries(category, name);
        COMMIT;
    """)
    await db.execute("PRAGMA foreign_keys = ON")
    logger.info("Migrated lore_entries to free-text categories")


async def _migrate_ledger_columns(db: aiosqlite.Connection) -> None:
    """Add any ledger columns missing from pre-existing tables (idempotent)."""
    for table, columns in LEDGER_COLUMN_MIGRATIONS.items():
        cur = await db.execute(f"PRAGMA table_info({table})")
        existing = {row[1] for row in await cur.fetchall()}
        for name, ddl in columns:
            if name not in existing:
                await db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
                logger.info("Added column %s.%s", table, name)


async def init_db() -> None:
    """Create tables and insert default settings that do not exist yet."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    async with get_db() as db:
        await db.execute("PRAGMA journal_mode=WAL")
        await db.executescript(SCHEMA)
        await _migrate_free_text_categories(db)
        await _migrate_ledger_columns(db)
        # Members created above level 1 before XP existed start at their own level's threshold.
        await db.execute("UPDATE party_members SET xp = MAX(xp, (level - 1) * 100), xp_to_next = level * 100 "
                         "WHERE level >= 1 AND xp_to_next != level * 100")
        # Not in SCHEMA: that runs before the migration has added thread_id to an older table.
        await db.execute("CREATE INDEX IF NOT EXISTS idx_lore_entries_thread ON lore_entries(thread_id)")
        await db.executemany(
            "INSERT OR IGNORE INTO system_settings (key, value, updated_at) "
            "VALUES (?, ?, CURRENT_TIMESTAMP)",
            list(DEFAULT_SETTINGS.items()),
        )
        await _seed_lore(db)
        await db.commit()
    IMAGES_DIR.mkdir(parents=True, exist_ok=True)
    logger.info("Database initialized at %s", DB_PATH)
