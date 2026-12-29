"""Locked images: files that are kept when they are no longer in use.

Functions that write must run inside the caller's transaction().
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from app.db.campaign_db import ASSETS_DIRNAME, DB_FILENAME
from app.db.connection import open_db, transaction
from app.schemas.gallery import LockedImage

# The folder of each type, below the assets folder.
FOLDERS = {"scene": "scenes", "portrait": "avatars"}


def read_all(conn: sqlite3.Connection) -> dict[str, LockedImage]:
    rows = conn.execute("SELECT * FROM locked_images")
    return {row["filename"]: LockedImage.model_validate(dict(row)) for row in rows}


def filenames(conn: sqlite3.Connection) -> set[str]:
    return {row["filename"] for row in conn.execute("SELECT filename FROM locked_images")}


def is_locked(campaign: Path, filename: str) -> bool:
    with open_db(campaign / DB_FILENAME) as db:
        row = db.execute("SELECT 1 FROM locked_images WHERE filename = ?", (filename,))
        return row.fetchone() is not None


def add(conn: sqlite3.Connection, lock: LockedImage) -> None:
    values = lock.model_dump()
    conn.execute(
        f"""
        INSERT OR IGNORE INTO locked_images ({", ".join(values)})
        VALUES ({", ".join(f":{column}" for column in values)})
        """,
        values,
    )


def remove(conn: sqlite3.Connection, filename: str) -> None:
    conn.execute("DELETE FROM locked_images WHERE filename = ?", (filename,))


def check_imported(campaign: Path) -> None:
    """Raise ValueError if an imported campaign holds an invalid lock. Locks without a
    file are dropped. Call before orphans are removed, as that reads the locks."""
    with open_db(campaign / DB_FILENAME) as db, transaction(db):
        for lock in read_all(db).values():
            path = campaign / ASSETS_DIRNAME / FOLDERS[lock.type] / lock.filename
            if not path.is_file():
                remove(db, lock.filename)
