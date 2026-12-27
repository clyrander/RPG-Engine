"""global.db: initialisation and the campaign registry."""

from __future__ import annotations

import sqlite3
from typing import Any

from app.config import Settings
from app.db.connection import open_db, utc_now
from app.db.migrations import GLOBAL_MIGRATIONS, migrate

EDITABLE_CAMPAIGN_FIELDS = frozenset(
    {"display_name", "description", "system_tag", "content_rating"}
)


def init_global_db(settings: Settings) -> None:
    path = settings.global_db_path
    migrate(path, GLOBAL_MIGRATIONS, backup_dir=settings.backups_dir, create=True)
    path.chmod(0o600)
    with open_db(path) as conn:
        conn.execute("PRAGMA journal_mode = WAL")


def list_campaigns(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Most recently played first; never-played campaigns sort by creation time."""
    rows = conn.execute(
        """
        SELECT * FROM campaigns
        ORDER BY COALESCE(last_played_at, created_at) DESC, slug
        """
    )
    return [dict(row) for row in rows]


def get_campaign(conn: sqlite3.Connection, slug: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM campaigns WHERE slug = ?", (slug,)).fetchone()
    return dict(row) if row else None


def insert_campaign(conn: sqlite3.Connection, campaign: dict[str, Any]) -> None:
    # The registry.json of a campaign deleted before the ratings existed has mature or nothing.
    rating = "explicit" if campaign.get("mature") else "general"
    conn.execute(
        """
        INSERT INTO campaigns
            (slug, display_name, description, system_tag, content_rating, created_at,
             last_played_at)
        VALUES
            (:slug, :display_name, :description, :system_tag, :content_rating, :created_at,
             :last_played_at)
        """,
        {"content_rating": rating, **campaign},
    )


def update_campaign(conn: sqlite3.Connection, slug: str, changes: dict[str, Any]) -> None:
    unknown = changes.keys() - EDITABLE_CAMPAIGN_FIELDS
    if unknown:
        raise ValueError(f"Fields cannot be edited: {sorted(unknown)}")
    if not changes:
        return
    # Column names come from the allowlist above, never from the caller.
    assignments = ", ".join(f"{field} = :{field}" for field in changes)
    conn.execute(
        f"UPDATE campaigns SET {assignments} WHERE slug = :slug",
        {**changes, "slug": slug},
    )


def mark_played(conn: sqlite3.Connection, slug: str) -> None:
    conn.execute(
        "UPDATE campaigns SET last_played_at = ? WHERE slug = ?", (utc_now(), slug)
    )


def delete_campaign(conn: sqlite3.Connection, slug: str) -> None:
    conn.execute("DELETE FROM campaigns WHERE slug = ?", (slug,))


def read_settings(conn: sqlite3.Connection) -> dict[str, str]:
    return {row["key"]: row["value"] for row in conn.execute("SELECT * FROM settings")}


def write_settings(
    conn: sqlite3.Connection, changes: dict[str, str | bool | int | float | None]
) -> None:
    """Store each value; None removes the setting. Numbers are kept as text, and booleans
    as "0" and "1"."""
    for key, value in changes.items():
        if value is None:
            conn.execute("DELETE FROM settings WHERE key = ?", (key,))
        else:
            conn.execute(
                """
                INSERT INTO settings (key, value) VALUES (?, ?)
                ON CONFLICT (key) DO UPDATE SET value = excluded.value
                """,
                (key, value),
            )
