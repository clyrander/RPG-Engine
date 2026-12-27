"""The campaign bible: the blueprint a campaign was made from, kept in its database.

It never changes during play, so it is not part of the state and its snapshots.

It is full of secrets. Never add it to a response model, a log, or the prompts for summaries
and pictures. The latter may only have bible_brief.boundaries() and looks(), and what
image_style takes from the tone and the style.
"""

from __future__ import annotations

import sqlite3

from app.schemas.blueprint import MAX_BYTES, Blueprint
from app.services import blueprint_check

KEY = "bible"


def read(conn: sqlite3.Connection) -> Blueprint | None:
    """None for a campaign that was not made from a blueprint."""
    row = conn.execute("SELECT value FROM campaign_meta WHERE key = ?", (KEY,)).fetchone()
    return Blueprint.model_validate_json(row["value"]) if row else None


def write(conn: sqlite3.Connection, blueprint: Blueprint) -> None:
    """Must run inside the caller's transaction()."""
    conn.execute(
        """
        INSERT INTO campaign_meta (key, value) VALUES (?, ?)
        ON CONFLICT (key) DO UPDATE SET value = excluded.value
        """,
        (KEY, blueprint.to_json()),
    )


def check_all(conn: sqlite3.Connection) -> None:
    """Raise ValueError if an imported database holds an invalid bible."""
    blueprint = read(conn)
    if blueprint is None:
        return
    errors, _ = blueprint_check.review(blueprint)
    if errors or len(blueprint.to_json().encode()) > MAX_BYTES:
        raise ValueError("The campaign bible is invalid")
