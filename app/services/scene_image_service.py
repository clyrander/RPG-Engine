"""Scene images: files in a campaign's assets folder, and a row for each in its database.

A file is written before its row is committed and removed after its row is gone. A crash
can therefore leave a file without a row, which startup removes, but not the reverse.
"""

from __future__ import annotations

import logging
import secrets
import sqlite3
import threading
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path

from pydantic import TypeAdapter, ValidationError

from app.config import Settings
from app.db.campaign_db import ASSETS_DIRNAME, DB_FILENAME, campaign_db_path, campaign_dir
from app.db.connection import open_db, transaction, utc_now
from app.errors import ImageInProgress, NotFound
from app.schemas.scene_image import SceneFilename, SceneImage
from app.services import campaign_service, image_locks
from app.services.image_files import image_extension

logger = logging.getLogger(__name__)

SCENES_DIRNAME = "scenes"
_filename = TypeAdapter(SceneFilename)

# Turns whose picture is being made, as (slug, client_turn_id). One process, as elsewhere.
_drawing: set[tuple[str, str]] = set()
_drawing_lock = threading.Lock()


@contextmanager
def drawing(slug: str, client_turn_id: str) -> Iterator[None]:
    """Reserve one turn's picture, so a double click does not make and bill two."""
    key = (slug, client_turn_id)
    with _drawing_lock:
        if key in _drawing:
            raise ImageInProgress("This picture is already being made")
        _drawing.add(key)
    try:
        yield
    finally:
        with _drawing_lock:
            _drawing.discard(key)


def turns_being_drawn(slug: str) -> set[str]:
    """Their client_turn_ids. Read this before the database: a picture finished in
    between is then seen as both stored and pending, instead of as neither."""
    with _drawing_lock:
        return {turn_id for campaign, turn_id in _drawing if campaign == slug}


def _scenes_dir(campaign: Path) -> Path:
    return campaign / ASSETS_DIRNAME / SCENES_DIRNAME


def image_path(campaign: Path, filename: str) -> Path:
    """The only place a filename becomes a path, so it is always validated here."""
    return _scenes_dir(campaign) / _filename.validate_python(filename)


def find_filename(db: sqlite3.Connection, turn_id: int) -> str | None:
    row = db.execute(
        "SELECT filename FROM scene_images WHERE turn_id = ?", (turn_id,)
    ).fetchone()
    return row["filename"] if row else None


def find_file(settings: Settings, slug: str, filename: str) -> Path:
    """The file of a picture that a turn in this campaign has."""
    with open_db(campaign_db_path(settings, slug)) as db:
        known = db.execute("SELECT 1 FROM scene_images WHERE filename = ?", (filename,))
        if known.fetchone() is None:
            raise NotFound("Image not found")
    path = image_path(campaign_dir(settings, slug), filename)
    if not path.is_file():
        raise NotFound("Image not found")
    return path


def store(
    conn: sqlite3.Connection,
    settings: Settings,
    slug: str,
    *,
    client_turn_id: str,
    data: bytes,
    prompt: str,
    model: str | None,
    draft: str | None = None,
) -> SceneImage:
    """Save the picture of a completed turn, replacing any earlier one.

    The turn is named by client_turn_id because SQLite reuses the id of an undone turn,
    and this picture may have been asked for before that. draft is the created_at of the
    queued draft it was painted from, which is removed with it. Without that draft the
    picture is no longer wanted.
    """
    extension = image_extension(data)
    if extension is None:
        raise ValueError("Not a supported image")
    filename = f"{secrets.token_hex(16)}{extension}"
    path = image_path(campaign_dir(settings, slug), filename)
    try:
        with campaign_service.editing(conn, settings, slug) as db:
            turn = db.execute(
                "SELECT id FROM turns WHERE client_turn_id = ? AND status = 'complete'",
                (client_turn_id,),
            ).fetchone()
            if turn is None:
                raise NotFound("Turn not found")
            image = SceneImage(
                turn_id=turn["id"],
                filename=filename,
                prompt=prompt,
                model=model,
                created_at=utc_now(),
            )
            if draft is not None:
                done = db.execute(
                    "DELETE FROM image_drafts "
                    "WHERE turn_id = ? AND status = 'queued' AND created_at = ?",
                    (image.turn_id, draft),
                )
                if done.rowcount == 0:
                    raise NotFound("The draft was removed or changed")
            replaced = find_filename(db, image.turn_id)
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with path.open("xb") as output:
                path.chmod(0o600)
                output.write(data)
            db.execute(
                """
                INSERT INTO scene_images (turn_id, filename, prompt, model, created_at)
                VALUES (:turn_id, :filename, :prompt, :model, :created_at)
                ON CONFLICT (turn_id) DO UPDATE SET
                    filename = excluded.filename,
                    prompt = excluded.prompt,
                    model = excluded.model,
                    created_at = excluded.created_at
                """,
                image.model_dump(),
            )
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    remove_file(settings, slug, replaced)
    return image


def remove_file(settings: Settings, slug: str, filename: str | None) -> None:
    """Delete a file whose row is gone, unless the player has locked it. Call after the
    commit, without files_lock.

    The lock keeps an export from losing a file that its copy of the database lists.
    Failing is harmless, as the next startup tries again.
    """
    if filename is None:
        return
    try:
        with campaign_service.files_lock:
            campaign = campaign_dir(settings, slug)
            path = image_path(campaign, filename)
            if not image_locks.is_locked(campaign, filename):
                path.unlink(missing_ok=True)
    except (OSError, sqlite3.Error, ValidationError) as exc:
        logger.warning("Could not delete a scene image in %s: %s", slug, exc)


# --- Startup and import ------------------------------------------------------


def _is_ours(path: Path) -> bool:
    try:
        _filename.validate_python(path.name)
    except ValidationError:
        return False
    return path.is_file() or path.is_symlink()


def remove_orphans(campaign: Path) -> int:
    """Delete files that are neither in use nor locked, and return how many. Only safe at
    startup or while holding files_lock."""
    folder = _scenes_dir(campaign)
    if not folder.is_dir():
        return 0
    with open_db(campaign / DB_FILENAME) as db:
        known = {row["filename"] for row in db.execute("SELECT filename FROM scene_images")}
        known |= image_locks.filenames(db)
    removed = 0
    for path in folder.iterdir():
        if path.name not in known and _is_ours(path):
            path.unlink()
            removed += 1
    return removed


def clear_orphans(settings: Settings, slugs: Iterable[str]) -> None:
    """Remove files that a crash left without a row. Only safe at startup."""
    for slug in slugs:
        try:
            remove_orphans(campaign_dir(settings, slug))
        except (OSError, sqlite3.Error) as exc:
            # Leftover files must not stop the app from starting.
            logger.warning("Could not clean up the scene images of %s: %s", slug, exc)


def check_imported(campaign: Path) -> None:
    """Raise ValueError if an imported campaign holds an invalid scene image.

    Rows without a file are dropped, so a lost picture does not cost the whole story.
    """
    with open_db(campaign / DB_FILENAME) as db, transaction(db):
        for row in db.execute("SELECT * FROM scene_images").fetchall():
            image = SceneImage.model_validate(dict(row))
            if not image_path(campaign, image.filename).is_file():
                db.execute("DELETE FROM scene_images WHERE turn_id = ?", (image.turn_id,))
    remove_orphans(campaign)
