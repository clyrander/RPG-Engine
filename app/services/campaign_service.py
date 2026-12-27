"""Campaign lifecycle: create, install and soft-delete."""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import tempfile
import threading
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.config import Settings
from app.db import global_db
from app.db.campaign_db import (
    DB_FILENAME,
    campaign_db_path,
    campaign_dir,
    create_campaign_files,
)
from app.db.connection import open_db, transaction, utc_now
from app.errors import NotFound, TurnInProgress
from app.schemas.blueprint import Blueprint
from app.services import state_service, world_service

SLUG_MAX_LENGTH = 63
# Letters that Unicode decomposition does not reduce to ASCII.
TRANSLITERATION = str.maketrans({"ø": "o", "æ": "ae", "ß": "ss", "đ": "d", "ł": "l", "þ": "th"})

# Serialises operations on campaign folders. The app runs as a single process.
files_lock = threading.Lock()
# Campaigns with a turn being generated. Added to only while holding files_lock.
_generating: set[str] = set()


def slugify(name: str) -> str:
    lowered = name.lower().translate(TRANSLITERATION)
    ascii_only = unicodedata.normalize("NFKD", lowered).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "_", ascii_only).strip("_")
    return slug[:SLUG_MAX_LENGTH].rstrip("_") or "campaign"


def _unique_slug(conn: sqlite3.Connection, settings: Settings, base: str) -> str:
    candidate, number = base, 1
    while (
        global_db.get_campaign(conn, candidate) is not None
        or campaign_dir(settings, candidate).exists()
    ):
        number += 1
        suffix = f"_{number}"
        candidate = base[: SLUG_MAX_LENGTH - len(suffix)] + suffix
    return candidate


@contextmanager
def staging_dir(settings: Settings) -> Iterator[Path]:
    """A private folder on the same filesystem as campaigns, always cleaned up."""
    path = Path(tempfile.mkdtemp(prefix="staging_", dir=settings.tmp_dir))
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def clear_tmp(settings: Settings) -> None:
    """Remove leftovers from a crash. Only safe at startup."""
    for path in settings.tmp_dir.iterdir():
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink(missing_ok=True)


def require_campaign(conn: sqlite3.Connection, slug: str) -> dict[str, Any]:
    campaign = global_db.get_campaign(conn, slug)
    if campaign is None:
        raise NotFound("Campaign not found")
    return campaign


def is_generating(slug: str) -> bool:
    return slug in _generating


@contextmanager
def generating(conn: sqlite3.Connection, slug: str) -> Iterator[dict[str, Any]]:
    """Reserve a campaign for one turn, so it cannot be deleted or play another."""
    with files_lock:
        campaign = require_campaign(conn, slug)
        if slug in _generating:
            raise TurnInProgress("The Dungeon Master is still answering the last turn")
        _generating.add(slug)
    try:
        yield campaign
    finally:
        _generating.discard(slug)


@contextmanager
def editing(
    conn: sqlite3.Connection, settings: Settings, slug: str
) -> Iterator[sqlite3.Connection]:
    """A transaction on the campaign's database for a quick edit by the player.

    The lock stops the campaign from being deleted meanwhile. Editing during a turn is
    fine: the turn's changes are applied to the state as it is when the answer arrives.
    """
    with files_lock:
        require_campaign(conn, slug)
        with open_db(campaign_db_path(settings, slug)) as db, transaction(db):
            yield db


def install(
    conn: sqlite3.Connection,
    settings: Settings,
    staged: Path,
    *,
    base_slug: str,
    display_name: str,
    description: str,
    system_tag: str,
    content_rating: str,
) -> dict[str, Any]:
    """Move a finished campaign folder into place and register it, or do neither."""
    with files_lock:
        slug = _unique_slug(conn, settings, base_slug)
        target = campaign_dir(settings, slug)
        campaign = {
            "slug": slug,
            "display_name": display_name,
            "description": description,
            "system_tag": system_tag,
            "content_rating": content_rating,
            "created_at": utc_now(),
            "last_played_at": None,
        }
        moved = False
        try:
            with transaction(conn):
                global_db.insert_campaign(conn, campaign)
                staged.rename(target)
                moved = True
        except BaseException:
            if moved:
                shutil.rmtree(target, ignore_errors=True)
            raise
        return campaign


def create(
    conn: sqlite3.Connection,
    settings: Settings,
    *,
    display_name: str,
    description: str,
    system_tag: str,
    content_rating: str,
    world: bool,
    start_terrain: str | None,
    seed: int | None,
    characters: list[dict[str, Any]],
    blueprint: Blueprint | None = None,
    prepare: Callable[[sqlite3.Connection], None] | None = None,
) -> dict[str, Any]:
    """Make a campaign with its world and party, or nothing if any of it is invalid.

    blueprint is only read for its places on the map. prepare can add more to the database,
    before the party arrives.
    """
    with staging_dir(settings) as staging:
        staged = staging / "campaign"
        create_campaign_files(staged)
        with open_db(staged / DB_FILENAME) as db, transaction(db):
            if world:
                world_service.set_up(
                    db, terrain=start_terrain, seed=seed, blueprint=blueprint
                )
            if prepare is not None:
                prepare(db)
            for choices in characters:
                state_service.create_character(db, choices)
        return install(
            conn,
            settings,
            staged,
            base_slug=slugify(display_name),
            display_name=display_name,
            description=description,
            system_tag=system_tag,
            content_rating=content_rating,
        )


def update(conn: sqlite3.Connection, slug: str, changes: dict[str, Any]) -> dict[str, Any]:
    require_campaign(conn, slug)
    global_db.update_campaign(conn, slug, changes)
    return require_campaign(conn, slug)


def soft_delete(conn: sqlite3.Connection, settings: Settings, slug: str) -> Path:
    """Move the campaign to the trash together with its registry details."""
    with files_lock:
        campaign = require_campaign(conn, slug)
        if slug in _generating:
            raise TurnInProgress("Wait for the Dungeon Master to finish the current turn")
        source = campaign_dir(settings, slug)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
        target = settings.trash_dir / f"{slug}_{stamp}"
        moved = False
        try:
            with transaction(conn):
                global_db.delete_campaign(conn, slug)
                if source.exists():
                    source.rename(target)
                    moved = True
                else:
                    target.mkdir(mode=0o700)
                (target / "registry.json").write_text(
                    json.dumps(campaign, ensure_ascii=False, indent=2), encoding="utf-8"
                )
        except BaseException:
            if moved:
                (target / "registry.json").unlink(missing_ok=True)
                target.rename(source)
            raise
        return target
