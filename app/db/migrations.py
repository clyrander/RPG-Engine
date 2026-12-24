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
)

CAMPAIGN_MIGRATIONS: tuple[Migration, ...] = (
    ("CREATE TABLE campaign_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",),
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
