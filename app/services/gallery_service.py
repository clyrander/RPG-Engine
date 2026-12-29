"""The gallery: every scene image and portrait of every campaign, locking and deleting.

A file is in use if a turn or a character names it. Replaced files are deleted by
scene_image_service and avatar_service, unless they are locked.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Collection
from datetime import UTC, datetime
from pathlib import Path

from pydantic import TypeAdapter, ValidationError

from app.config import Settings
from app.db import global_db
from app.db.campaign_db import ASSETS_DIRNAME, campaign_db_path, campaign_dir
from app.db.connection import open_db
from app.errors import Conflict, NotFound
from app.schemas.gallery import GalleryImage, ImageFilter, ImageType, LockedImage
from app.schemas.scene_image import SceneFilename
from app.services import (
    avatar_service,
    campaign_service,
    character_service,
    image_locks,
    scene_image_service,
)

logger = logging.getLogger(__name__)

_filename = TypeAdapter(SceneFilename)


def _is_file(path: Path) -> bool:
    return path.is_file() and not path.is_symlink()


def find_file(settings: Settings, slug: str, kind: ImageType, filename: str) -> Path:
    """A file in one of the image folders, in use or not. Links are refused."""
    folder = campaign_dir(settings, slug) / ASSETS_DIRNAME / image_locks.FOLDERS[kind]
    path = folder / _filename.validate_python(filename)
    if folder.is_symlink() or not _is_file(path):
        raise NotFound("Image not found")
    return path


def _modified(path: Path) -> str:
    moment = datetime.fromtimestamp(path.stat().st_mtime, UTC)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _active(db: sqlite3.Connection, kind: ImageType) -> dict[str, sqlite3.Row]:
    """The row that names each file in use."""
    if kind == "scene":
        return {row["filename"]: row for row in db.execute("SELECT * FROM scene_images")}
    rows = db.execute(
        "SELECT id, name, class_name, visual_prompt, avatar_path FROM characters "
        "WHERE avatar_path IS NOT NULL"
    )
    return {row["avatar_path"].removeprefix("avatars/"): row for row in rows}


# --- Restoring ---------------------------------------------------------------


def _turn_id(db: sqlite3.Connection, lock: LockedImage) -> int | None:
    row = db.execute(
        "SELECT id FROM turns WHERE client_turn_id = ? AND status = 'complete'",
        (lock.client_turn_id,),
    ).fetchone()
    return row["id"] if row else None


def _is_owner(row: sqlite3.Row, lock: LockedImage) -> bool:
    """Whether this is still who the portrait was locked for, as SQLite reuses ids."""
    return row["class_name"] == lock.class_name and (
        row["name"] == lock.name or (lock.prompt != "" and row["visual_prompt"] == lock.prompt)
    )


def _can_restore(db: sqlite3.Connection, lock: LockedImage) -> bool:
    if lock.type == "scene":
        return _turn_id(db, lock) is not None
    row = db.execute(
        "SELECT name, class_name, visual_prompt FROM characters WHERE id = ?",
        (lock.character_id,),
    ).fetchone()
    return row is not None and _is_owner(row, lock)


# --- Listing -----------------------------------------------------------------


def _campaign_images(
    db: sqlite3.Connection, settings: Settings, campaign: dict[str, str]
) -> list[GalleryImage]:
    assets = campaign_dir(settings, campaign["slug"]) / ASSETS_DIRNAME
    locks = image_locks.read_all(db)
    images = []
    for kind, dirname in image_locks.FOLDERS.items():
        folder = assets / dirname
        if folder.is_symlink() or not folder.is_dir():
            continue
        active = _active(db, kind)
        for path in folder.iterdir():
            try:
                _filename.validate_python(path.name)
            except ValidationError:
                continue
            if not _is_file(path):
                continue
            row, lock = active.get(path.name), locks.get(path.name)
            name = prompt = created_at = ""
            if lock:
                name, prompt, created_at = lock.name, lock.prompt, lock.created_at
            if row is not None and kind == "scene":
                prompt, created_at = row["prompt"], row["created_at"]
            elif row is not None:
                name, prompt = row["name"], row["visual_prompt"]
            images.append(
                GalleryImage(
                    slug=campaign["slug"],
                    campaign_name=campaign["display_name"],
                    type=kind,
                    filename=path.name,
                    name=name,
                    prompt=prompt,
                    created_at=created_at or _modified(path),
                    size=path.stat().st_size,
                    in_use=row is not None,
                    locked=lock is not None,
                    can_restore=row is None and lock is not None and _can_restore(db, lock),
                )
            )
    return images


def list_images(
    conn: sqlite3.Connection,
    settings: Settings,
    *,
    unavailable: Collection[str],
    show: ImageFilter = "all",
) -> list[GalleryImage]:
    """The images of every campaign that loaded, newest first."""
    images: list[GalleryImage] = []
    for campaign in global_db.list_campaigns(conn):
        slug = campaign["slug"]
        if slug in unavailable:
            continue
        try:
            path = campaign_db_path(settings, slug)
            with campaign_service.files_lock, open_db(path) as db:
                images += _campaign_images(db, settings, campaign)
        except (OSError, sqlite3.Error, ValueError) as exc:
            logger.warning("Could not list the images of %s: %s", slug, exc)
    if show == "unused":
        images = [image for image in images if not image.in_use]
    elif show != "all":
        images = [image for image in images if image.type == show]
    return sorted(images, key=lambda image: image.created_at, reverse=True)


# --- Changing ----------------------------------------------------------------


def lock(
    conn: sqlite3.Connection, settings: Settings, slug: str, kind: ImageType, filename: str
) -> None:
    """Keep an image in use when it is later replaced."""
    with campaign_service.editing(conn, settings, slug) as db:
        path = find_file(settings, slug, kind, filename)
        if filename in image_locks.filenames(db):
            return
        row = _active(db, kind).get(filename)
        if row is None:
            raise Conflict("Only a picture in use can be locked")
        if kind == "scene":
            turn = db.execute(
                "SELECT client_turn_id FROM turns WHERE id = ?", (row["turn_id"],)
            ).fetchone()
            details = {
                "client_turn_id": turn["client_turn_id"],
                "prompt": row["prompt"],
                "model": row["model"],
                "created_at": row["created_at"],
            }
        else:
            details = {
                "character_id": row["id"],
                "class_name": row["class_name"],
                "name": row["name"],
                "prompt": row["visual_prompt"],
                "created_at": _modified(path),
            }
        image_locks.add(db, LockedImage(filename=filename, type=kind, **details))


def unlock(
    conn: sqlite3.Connection,
    settings: Settings,
    slug: str,
    kind: ImageType,
    filename: str,
    *,
    discard: bool,
) -> None:
    """Unlock an image. One that is not in use is deleted, which discard must allow."""
    with campaign_service.editing(conn, settings, slug) as db:
        find_file(settings, slug, kind, filename)
        if filename not in image_locks.filenames(db):
            return
        unused = filename not in _active(db, kind)
        if unused and not discard:
            raise Conflict("This picture is not in use, so unlocking would delete it")
        image_locks.remove(db, filename)
    if unused:
        _remove_file(settings, slug, kind, filename)


def restore(
    conn: sqlite3.Connection, settings: Settings, slug: str, kind: ImageType, filename: str
) -> None:
    """Use a locked image again. The one it replaces is deleted unless it is locked."""
    replaced: str | None = None
    with campaign_service.editing(conn, settings, slug) as db:
        find_file(settings, slug, kind, filename)
        found = image_locks.read_all(db).get(filename)
        if found is None or found.type != kind:
            raise Conflict("Only a locked picture can be restored")
        if filename in _active(db, kind):
            return
        if not _can_restore(db, found):
            owner = "turn" if kind == "scene" else "character"
            raise Conflict(f"The {owner} of this picture is no longer there")
        if kind == "scene":
            turn_id = _turn_id(db, found)
            replaced = scene_image_service.find_filename(db, turn_id)
            db.execute(
                """
                INSERT INTO scene_images (turn_id, filename, prompt, model, created_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT (turn_id) DO UPDATE SET
                    filename = excluded.filename,
                    prompt = excluded.prompt,
                    model = excluded.model,
                    created_at = excluded.created_at
                """,
                (turn_id, filename, found.prompt, found.model, found.created_at),
            )
        else:
            character = character_service.get(db, found.character_id)
            if character.avatar_path:
                replaced = character.avatar_path.removeprefix("avatars/")
            changed = character.model_copy(update={"avatar_path": f"avatars/{filename}"})
            character_service.save(db, changed)
    if replaced:
        _remove_file(settings, slug, kind, replaced)


def _remove_file(settings: Settings, slug: str, kind: ImageType, filename: str) -> None:
    if kind == "scene":
        scene_image_service.remove_file(settings, slug, filename)
    else:
        avatar_service.remove_file(settings, slug, f"avatars/{filename}")


def delete(
    conn: sqlite3.Connection,
    settings: Settings,
    slug: str,
    kind: ImageType,
    filename: str,
    *,
    detach: bool,
) -> None:
    """Delete an image. One in use is taken from its turn or character, which detach
    must allow."""
    with campaign_service.editing(conn, settings, slug) as db:
        find_file(settings, slug, kind, filename)
        if filename in image_locks.filenames(db):
            raise Conflict("Unlock this picture before deleting it")
        if filename in _active(db, kind):
            if not detach:
                raise Conflict("This picture is in use")
            if kind == "scene":
                db.execute("DELETE FROM scene_images WHERE filename = ?", (filename,))
            else:
                db.execute(
                    "UPDATE characters SET avatar_path = NULL WHERE avatar_path = ?",
                    (f"avatars/{filename}",),
                )
    _remove_file(settings, slug, kind, filename)


def delete_unused(
    conn: sqlite3.Connection, settings: Settings, *, unavailable: Collection[str]
) -> int:
    """Delete every image that is neither in use nor locked, and return how many."""
    deleted = 0
    for campaign in global_db.list_campaigns(conn):
        slug = campaign["slug"]
        if slug in unavailable:
            continue
        try:
            # Images are written and committed under this lock, so none is half saved.
            with campaign_service.files_lock:
                folder = campaign_dir(settings, slug)
                deleted += scene_image_service.remove_orphans(folder)
                deleted += avatar_service.remove_orphans(folder)
        except (OSError, sqlite3.Error) as exc:
            logger.warning("Could not delete the unused images of %s: %s", slug, exc)
    return deleted
