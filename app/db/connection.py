"""Shared SQLite connection helpers."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path


def utc_now() -> str:
    """Fixed-width UTC timestamp, so string order equals time order."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def connect(path: Path, *, create: bool = False) -> sqlite3.Connection:
    """Open a database in autocommit mode; use transaction() for writes.

    Without create=True a missing file is an error instead of a new empty database.
    """
    mode = "rwc" if create else "rw"
    conn = sqlite3.connect(
        f"{path.resolve().as_uri()}?mode={mode}",
        uri=True,
        isolation_level=None,
        timeout=10,
        check_same_thread=False,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA trusted_schema = OFF")
    return conn


@contextmanager
def open_db(path: Path) -> Iterator[sqlite3.Connection]:
    with closing(connect(path)) as conn:
        yield conn


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """All-or-nothing write. Takes the write lock up front."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def snapshot(source: Path, target: Path) -> None:
    """Write a consistent, self-contained copy of a possibly live database."""
    with closing(connect(source)) as src, closing(connect(target, create=True)) as dst:
        src.backup(dst)
        # The copy inherits WAL mode; switch it so it is a single portable file.
        dst.execute("PRAGMA journal_mode = DELETE")
    target.chmod(0o600)
