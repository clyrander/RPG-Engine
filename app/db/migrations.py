"""Schema migrations for both database types.

PRAGMA user_version is the only version source. Migration N (1-based position in
the tuple) takes a database from version N-1 to N. Never edit a migration that has
shipped: append a new one.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from app.db.connection import connect, snapshot, transaction
from app.errors import MigrationError

# Each migration is a tuple of single SQL statements.
Migration = tuple[str, ...]

GLOBAL_MIGRATIONS: tuple[Migration, ...] = (
    (
        """
        CREATE TABLE campaigns (
            slug           TEXT PRIMARY KEY,
            display_name   TEXT NOT NULL,
            description    TEXT NOT NULL DEFAULT '',
            system_tag     TEXT NOT NULL DEFAULT 'dnd5e',
            created_at     TEXT NOT NULL,
            last_played_at TEXT
        )
        """,
        """
        CREATE TABLE admin (
            id             INTEGER PRIMARY KEY CHECK (id = 1),
            username       TEXT NOT NULL,
            password_hash  TEXT NOT NULL,
            totp_secret    TEXT,
            totp_enabled   INTEGER NOT NULL DEFAULT 0 CHECK (totp_enabled IN (0, 1)),
            totp_last_step INTEGER NOT NULL DEFAULT 0,
            created_at     TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE sessions (
            token_hash TEXT PRIMARY KEY,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL
        )
        """,
        "CREATE TABLE recovery_codes (code_hash TEXT PRIMARY KEY)",
        """
        CREATE TABLE login_attempts (
            id           INTEGER PRIMARY KEY,
            client_ip    TEXT NOT NULL,
            attempted_at TEXT NOT NULL
        )
        """,
        "CREATE INDEX idx_login_attempts ON login_attempts (client_ip, attempted_at)",
        "CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    ),
    (
        """
        ALTER TABLE campaigns ADD COLUMN mature INTEGER NOT NULL DEFAULT 0
        CHECK (mature IN (0, 1))
        """,
    ),
    # Four ratings instead of mature or not.
    (
        """
        ALTER TABLE campaigns ADD COLUMN content_rating TEXT NOT NULL DEFAULT 'general'
        CHECK (content_rating IN ('general', 'sensitive', 'nsfw', 'explicit'))
        """,
        "UPDATE campaigns SET content_rating = 'explicit' WHERE mature = 1",
        "ALTER TABLE campaigns DROP COLUMN mature",
    ),
)

CAMPAIGN_MIGRATIONS: tuple[Migration, ...] = (
    ("CREATE TABLE campaign_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",),
    (
        """
        CREATE TABLE turns (
            id             INTEGER PRIMARY KEY,
            client_turn_id TEXT NOT NULL UNIQUE,
            status         TEXT NOT NULL CHECK (status IN ('pending', 'complete', 'failed')),
            player_text    TEXT NOT NULL,
            dice_pool      TEXT NOT NULL DEFAULT '[]',
            model          TEXT,
            parse_status   TEXT,
            raw_reply      TEXT,
            error          TEXT,
            state_before   TEXT,
            created_at     TEXT NOT NULL,
            completed_at   TEXT
        ) STRICT
        """,
        """
        CREATE TABLE messages (
            id       INTEGER PRIMARY KEY,
            turn_id  INTEGER NOT NULL REFERENCES turns (id) ON DELETE CASCADE,
            position INTEGER NOT NULL,
            speaker  TEXT NOT NULL,
            type     TEXT NOT NULL CHECK (type IN ('narration', 'character', 'dice_check')),
            action   TEXT,
            text     TEXT NOT NULL,
            UNIQUE (turn_id, position)
        ) STRICT
        """,
        """
        CREATE TABLE campaign_state (
            id        INTEGER PRIMARY KEY CHECK (id = 1),
            total_cp  INTEGER NOT NULL DEFAULT 0 CHECK (total_cp >= 0),
            in_combat INTEGER NOT NULL DEFAULT 0 CHECK (in_combat IN (0, 1)),
            ambience  TEXT
        ) STRICT
        """,
        "INSERT INTO campaign_state (id) VALUES (1)",
        """
        CREATE TABLE inventory_items (
            id       INTEGER PRIMARY KEY,
            name     TEXT NOT NULL,
            name_key TEXT NOT NULL UNIQUE,
            quantity INTEGER NOT NULL CHECK (quantity > 0),
            note     TEXT NOT NULL DEFAULT ''
        ) STRICT
        """,
        """
        CREATE TABLE npcs (
            id          INTEGER PRIMARY KEY,
            name        TEXT NOT NULL,
            name_key    TEXT NOT NULL UNIQUE,
            disposition INTEGER NOT NULL DEFAULT 0 CHECK (disposition BETWEEN -100 AND 100),
            note        TEXT NOT NULL DEFAULT ''
        ) STRICT
        """,
        """
        CREATE TABLE journal_entries (
            id         INTEGER PRIMARY KEY,
            turn_id    INTEGER REFERENCES turns (id) ON DELETE SET NULL,
            text       TEXT NOT NULL,
            created_at TEXT NOT NULL
        ) STRICT
        """,
        "CREATE INDEX idx_journal_turn ON journal_entries (turn_id)",
    ),
    (
        """
        CREATE TABLE characters (
            id                  INTEGER PRIMARY KEY,
            name                TEXT NOT NULL,
            name_key            TEXT NOT NULL UNIQUE,
            role                TEXT NOT NULL CHECK (role IN ('pc', 'companion', 'npc')),
            class_name          TEXT NOT NULL,
            subclass            TEXT,
            level               INTEGER NOT NULL CHECK (level BETWEEN 1 AND 20),
            xp                  INTEGER NOT NULL CHECK (xp >= 0),
            hp_current          INTEGER NOT NULL CHECK (hp_current BETWEEN 0 AND hp_max),
            hp_max              INTEGER NOT NULL CHECK (hp_max > 0),
            temp_hp             INTEGER NOT NULL CHECK (temp_hp >= 0),
            ac                  INTEGER NOT NULL CHECK (ac >= 0),
            hit_dice_remaining  INTEGER NOT NULL CHECK (hit_dice_remaining BETWEEN 0 AND level),
            abilities           TEXT NOT NULL,
            skill_proficiencies TEXT NOT NULL,
            expertise           TEXT NOT NULL,
            save_proficiencies  TEXT NOT NULL,
            unlocked_features   TEXT NOT NULL,
            spells              TEXT NOT NULL,
            spell_slots_used    TEXT NOT NULL,
            level_choices       TEXT NOT NULL,
            visual_prompt       TEXT NOT NULL,
            avatar_path         TEXT,
            trust_note          TEXT NOT NULL
        ) STRICT
        """,
    ),
    ("ALTER TABLE turns ADD COLUMN state_after TEXT",),
    (
        """
        CREATE TABLE scene_images (
            turn_id    INTEGER PRIMARY KEY REFERENCES turns (id) ON DELETE CASCADE,
            filename   TEXT NOT NULL UNIQUE,
            prompt     TEXT NOT NULL,
            model      TEXT,
            created_at TEXT NOT NULL
        ) STRICT
        """,
    ),
    # Death saves only exist at 0 hit points, so forgetting to reset them is an error.
    (
        """
        ALTER TABLE characters ADD COLUMN death_save_successes INTEGER NOT NULL DEFAULT 0
        CHECK (death_save_successes BETWEEN 0 AND 3
               AND (hp_current = 0 OR death_save_successes = 0))
        """,
        """
        ALTER TABLE characters ADD COLUMN death_save_failures INTEGER NOT NULL DEFAULT 0
        CHECK (death_save_failures BETWEEN 0 AND 3
               AND (hp_current = 0 OR death_save_failures = 0))
        """,
    ),
    # Relationships replace npcs.disposition, which is kept but no longer used. An empty
    # target is the party. The ids and rounding match relationship_service.from_disposition.
    (
        """
        CREATE TABLE relationships (
            id         INTEGER PRIMARY KEY,
            name       TEXT NOT NULL,
            name_key   TEXT NOT NULL,
            target     TEXT NOT NULL,
            target_key TEXT NOT NULL,
            bond       INTEGER NOT NULL CHECK (bond BETWEEN -10 AND 10),
            mood       INTEGER NOT NULL CHECK (mood BETWEEN -4 AND 4),
            mood_turn  INTEGER NOT NULL CHECK (mood_turn >= 0),
            UNIQUE (name_key, target_key),
            CHECK (name_key <> target_key),
            CHECK (bond + mood BETWEEN -10 AND 10)
        ) STRICT
        """,
        """
        CREATE TABLE relationship_events (
            id              INTEGER PRIMARY KEY,
            relationship_id INTEGER NOT NULL REFERENCES relationships (id) ON DELETE CASCADE,
            kind            TEXT NOT NULL CHECK (kind IN ('minor', 'major')),
            text            TEXT NOT NULL,
            turn_number     INTEGER NOT NULL CHECK (turn_number >= 0)
        ) STRICT
        """,
        "CREATE INDEX idx_relationship_events ON relationship_events (relationship_id)",
        """
        INSERT INTO relationships
            (id, name, name_key, target, target_key, bond, mood, mood_turn)
        SELECT id, name, name_key, '', '',
               (ABS(disposition) + 5) / 10 * SIGN(disposition), 0, 0
        FROM npcs WHERE ABS(disposition) >= 5 AND name_key <> ''
        """,
    ),
    # The world. It stays off in existing campaigns until the player sets it up. Seeds have
    # 53 bits, so that JavaScript can read them exactly.
    (
        """
        CREATE TABLE world (
            id                INTEGER PRIMARY KEY CHECK (id = 1),
            seed              INTEGER NOT NULL CHECK (seed BETWEEN 0 AND 9007199254740991),
            generator_version INTEGER NOT NULL DEFAULT 1 CHECK (generator_version >= 1),
            enabled           INTEGER NOT NULL DEFAULT 0 CHECK (enabled IN (0, 1)),
            q                 INTEGER NOT NULL DEFAULT 0 CHECK (q BETWEEN -10000 AND 10000),
            r                 INTEGER NOT NULL DEFAULT 0 CHECK (r BETWEEN -10000 AND 10000),
            minutes           INTEGER NOT NULL DEFAULT 480 CHECK (minutes >= 0),
            ticks             INTEGER NOT NULL DEFAULT 0 CHECK (ticks >= 0),
            tick_turn         INTEGER NOT NULL DEFAULT 0 CHECK (tick_turn >= 0)
        ) STRICT
        """,
        "INSERT INTO world (id, seed) VALUES (1, random() & 9007199254740991)",
        """
        CREATE TABLE world_hexes (
            q       INTEGER NOT NULL CHECK (q BETWEEN -10000 AND 10000),
            r       INTEGER NOT NULL CHECK (r BETWEEN -10000 AND 10000),
            turn_id INTEGER REFERENCES turns (id) ON DELETE CASCADE,
            PRIMARY KEY (q, r)
        ) STRICT
        """,
        "CREATE INDEX idx_world_hexes_turn ON world_hexes (turn_id)",
        """
        CREATE TABLE world_landmarks (
            id       INTEGER PRIMARY KEY,
            name     TEXT NOT NULL,
            name_key TEXT NOT NULL UNIQUE,
            kind     TEXT NOT NULL,
            q        INTEGER NOT NULL CHECK (q BETWEEN -10000 AND 10000),
            r        INTEGER NOT NULL CHECK (r BETWEEN -10000 AND 10000),
            note     TEXT NOT NULL DEFAULT '',
            source   TEXT NOT NULL CHECK (source IN ('generated', 'dm', 'player'))
        ) STRICT
        """,
        """
        CREATE TABLE world_realms (
            id       INTEGER PRIMARY KEY,
            name     TEXT NOT NULL,
            name_key TEXT NOT NULL UNIQUE,
            kind     TEXT NOT NULL,
            note     TEXT NOT NULL DEFAULT '',
            cell_x   INTEGER NOT NULL,
            cell_y   INTEGER NOT NULL,
            UNIQUE (cell_x, cell_y)
        ) STRICT
        """,
        """
        CREATE TABLE world_relations (
            realm_a INTEGER NOT NULL REFERENCES world_realms (id) ON DELETE CASCADE,
            realm_b INTEGER NOT NULL REFERENCES world_realms (id) ON DELETE CASCADE,
            tension INTEGER NOT NULL CHECK (tension BETWEEN 0 AND 10),
            PRIMARY KEY (realm_a, realm_b),
            CHECK (realm_a < realm_b)
        ) STRICT
        """,
        """
        CREATE TABLE world_events (
            id      INTEGER PRIMARY KEY,
            kind    TEXT NOT NULL,
            text    TEXT NOT NULL,
            q       INTEGER NOT NULL CHECK (q BETWEEN -10000 AND 10000),
            r       INTEGER NOT NULL CHECK (r BETWEEN -10000 AND 10000),
            minutes INTEGER NOT NULL CHECK (minutes >= 0),
            expires INTEGER NOT NULL CHECK (expires >= minutes)
        ) STRICT
        """,
    ),
    # Rests are turns, with the choices and Hit Dice rolls kept as JSON in rest.
    (
        """
        ALTER TABLE turns ADD COLUMN kind TEXT NOT NULL DEFAULT 'play'
        CHECK (kind IN ('play', 'short_rest', 'long_rest', 'ooc'))
        """,
        "ALTER TABLE turns ADD COLUMN rest TEXT",
        "ALTER TABLE characters ADD COLUMN features_used TEXT NOT NULL DEFAULT '{}'",
    ),
    (
        """
        CREATE TABLE quests (
            id        INTEGER PRIMARY KEY,
            title     TEXT NOT NULL,
            title_key TEXT NOT NULL UNIQUE,
            status    TEXT NOT NULL CHECK (status IN ('active', 'completed', 'failed')),
            note      TEXT NOT NULL DEFAULT ''
        ) STRICT
        """,
    ),
    # The story up to and including a turn, which goes when that turn does.
    (
        """
        CREATE TABLE story_summaries (
            turn_id    INTEGER PRIMARY KEY REFERENCES turns (id) ON DELETE CASCADE,
            text       TEXT NOT NULL,
            created_at TEXT NOT NULL
        ) STRICT
        """,
    ),
    (
        """
        ALTER TABLE messages ADD COLUMN edited INTEGER NOT NULL DEFAULT 0
        CHECK (edited IN (0, 1))
        """,
    ),
    # The dice behind a message, as JSON.
    ("ALTER TABLE messages ADD COLUMN dice TEXT NOT NULL DEFAULT '[]'",),
    # Who a character is. Only the player changes these.
    (
        "ALTER TABLE characters ADD COLUMN species TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE characters ADD COLUMN languages TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE characters ADD COLUMN backstory TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE characters ADD COLUMN personality TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE characters ADD COLUMN secrets TEXT NOT NULL DEFAULT ''",
        """
        ALTER TABLE characters ADD COLUMN starting_disposition TEXT NOT NULL DEFAULT 'neutral'
        CHECK (starting_disposition IN ('hostile', 'wary', 'neutral', 'friendly', 'allied'))
        """,
        """
        ALTER TABLE characters ADD COLUMN romanceable INTEGER NOT NULL DEFAULT 0
        CHECK (romanceable IN (0, 1))
        """,
    ),
    # The Dungeon Master's secrets, as JSON. The row is missing until a plan is tried.
    (
        """
        CREATE TABLE dm_notebook (
            id   INTEGER PRIMARY KEY CHECK (id = 1),
            data TEXT NOT NULL
        ) STRICT
        """,
    ),
    # The fight going on, as JSON. The row is missing until the first one.
    (
        """
        CREATE TABLE combat (
            id   INTEGER PRIMARY KEY CHECK (id = 1),
            data TEXT NOT NULL
        ) STRICT
        """,
    ),
    # The name an authored place has in the blueprint, as the player can rename it. Until now
    # the known ones were always stored first, in the order of the layout. The journeys are
    # JSON, and the row is missing until the first one.
    (
        "ALTER TABLE world_landmarks ADD COLUMN origin TEXT NOT NULL DEFAULT ''",
        """
        UPDATE world_landmarks SET origin = COALESCE((
            SELECT name FROM (
                SELECT json_extract(place.value, '$.name') AS name,
                       ROW_NUMBER() OVER (ORDER BY place.key) AS number
                FROM json_each(
                    (SELECT value FROM campaign_meta WHERE key = 'world_layout'), '$.places'
                ) AS place
                WHERE json_extract(place.value, '$.known')
            )
            WHERE number = world_landmarks.id
        ), '')
        WHERE source = 'generated'
        """,
        """
        CREATE TABLE world_journeys (
            id   INTEGER PRIMARY KEY CHECK (id = 1),
            data TEXT NOT NULL
        ) STRICT
        """,
    ),
    # An optional LoRA for pictures of a character. Without a name there is none.
    (
        "ALTER TABLE characters ADD COLUMN lora_name TEXT",
        "ALTER TABLE characters ADD COLUMN lora_trigger TEXT",
        """
        ALTER TABLE characters ADD COLUMN lora_weight REAL NOT NULL DEFAULT 0.8
        CHECK (lora_weight BETWEEN 0 AND 2)
        """,
    ),
    # Pictures the player keeps when they are replaced, and what is needed to restore them.
    # No foreign keys, as undoing a turn deletes characters and inserts them again.
    (
        """
        CREATE TABLE locked_images (
            filename       TEXT PRIMARY KEY,
            type           TEXT NOT NULL CHECK (type IN ('scene', 'portrait')),
            client_turn_id TEXT,
            character_id   INTEGER,
            class_name     TEXT,
            name           TEXT NOT NULL DEFAULT '',
            prompt         TEXT NOT NULL DEFAULT '',
            model          TEXT,
            created_at     TEXT NOT NULL
        ) STRICT
        """,
    ),
    # What can be seen at the end of a turn, in English, as JSON. NULL until there is one, and
    # again once the turn is edited.
    ("ALTER TABLE turns ADD COLUMN scene_brief TEXT",),
    # Image prompts waiting for the player's review, or approved and waiting to be painted.
    # A painted one is removed, as its picture is then in scene_images.
    (
        """
        CREATE TABLE image_drafts (
            turn_id         INTEGER PRIMARY KEY REFERENCES turns (id) ON DELETE CASCADE,
            status          TEXT NOT NULL CHECK (status IN ('draft', 'queued')),
            positive_prompt TEXT NOT NULL,
            negative_prompt TEXT NOT NULL,
            people          INTEGER NOT NULL CHECK (people >= 0),
            atmosphere      INTEGER NOT NULL CHECK (atmosphere IN (0, 1)),
            note            TEXT,
            created_at      TEXT NOT NULL
        ) STRICT
        """,
    ),
)


def schema_version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def migrate(
    path: Path,
    migrations: tuple[Migration, ...],
    *,
    backup_dir: Path | None = None,
    create: bool = False,
) -> int:
    """Bring a database up to date and return its version.

    Every migration commits together with its version bump, so a failure leaves the
    database at the last version that fully applied.
    """
    target = len(migrations)
    try:
        with closing(connect(path, create=create)) as conn:
            current = schema_version(conn)
            if current > target:
                raise MigrationError(
                    f"Database version {current} is newer than supported version {target}"
                )
            if current == target:
                return current
            if backup_dir is not None and current > 0:
                stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
                label = path.stem if path.stem == "global" else path.parent.name
                snapshot(path, backup_dir / f"{label}_v{current}_{stamp}.db")
            for version in range(current + 1, target + 1):
                with transaction(conn):
                    for statement in migrations[version - 1]:
                        conn.execute(statement)
                    conn.execute(f"PRAGMA user_version = {version}")
            return target
    except (sqlite3.Error, OSError) as exc:
        raise MigrationError(f"Could not migrate {path.name}: {exc}") from exc
