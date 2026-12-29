"""Portraits of characters: files in a campaign's assets folder, named by avatar_path.

As with scene images, a file is written before the sheet that names it is saved and removed
afterwards, so a crash can only leave a file too many. Startup removes those.
"""

from __future__ import annotations

import logging
import secrets
import sqlite3
from collections.abc import Iterable
from pathlib import Path

from pydantic import TypeAdapter, ValidationError

from app.config import Settings
from app.db.campaign_db import ASSETS_DIRNAME, DB_FILENAME, campaign_db_path, campaign_dir
from app.db.connection import open_db, transaction
from app.errors import Conflict, InvalidImage, NotFound
from app.schemas.character import Character, CharacterOut, PaintedOut
from app.schemas.scene_image import SceneFilename
from app.services import (
    bible_brief,
    bible_service,
    campaign_service,
    character_service,
    illustration_service,
    image_locks,
    prompt_service,
    scene_image_service,
)
from app.services.image_files import image_extension

logger = logging.getLogger(__name__)

AVATARS_DIRNAME = "avatars"
_filename = TypeAdapter(SceneFilename)


def _avatars_dir(campaign: Path) -> Path:
    return campaign / ASSETS_DIRNAME / AVATARS_DIRNAME


def _file_path(campaign: Path, avatar_path: str) -> Path:
    """The file of an avatar_path. ValidationError unless this app named it."""
    folder, _, filename = avatar_path.rpartition("/")
    name = _filename.validate_python(filename if folder == AVATARS_DIRNAME else "")
    return _avatars_dir(campaign) / name


def find_file(settings: Settings, slug: str, filename: str) -> Path:
    """The file of a portrait that a character in this campaign has."""
    avatar_path = f"{AVATARS_DIRNAME}/{filename}"
    with open_db(campaign_db_path(settings, slug)) as db:
        known = db.execute("SELECT 1 FROM characters WHERE avatar_path = ?", (avatar_path,))
        if known.fetchone() is None:
            raise NotFound("Image not found")
    path = _file_path(campaign_dir(settings, slug), avatar_path)
    if not path.is_file():
        raise NotFound("Image not found")
    return path


def remove_file(settings: Settings, slug: str, avatar_path: str | None) -> None:
    """Delete a file no sheet names any more, unless the player has locked it. Call after
    the commit, without files_lock."""
    if avatar_path is None:
        return
    try:
        with campaign_service.files_lock:
            campaign = campaign_dir(settings, slug)
            path = _file_path(campaign, avatar_path)
            if not image_locks.is_locked(campaign, path.name):
                path.unlink(missing_ok=True)
    except (OSError, sqlite3.Error, ValidationError) as exc:
        logger.warning("Could not delete a portrait in %s: %s", slug, exc)


def _is_same(old: Character, new: Character) -> bool:
    """Whether this is still who the portrait was made for, as SQLite reuses ids."""
    return old.class_name == new.class_name and (
        old.name == new.name or old.visual_prompt == new.visual_prompt
    )


def store(
    conn: sqlite3.Connection,
    settings: Settings,
    slug: str,
    character_id: int,
    data: bytes,
    *,
    made_for: Character | None = None,
) -> CharacterOut:
    """Give a character a portrait, replacing any earlier one."""
    extension = image_extension(data)
    if extension is None:
        raise InvalidImage("The portrait must be a PNG, JPEG or WebP image")
    avatar_path = f"{AVATARS_DIRNAME}/{secrets.token_hex(16)}{extension}"
    path = _file_path(campaign_dir(settings, slug), avatar_path)
    try:
        with campaign_service.editing(conn, settings, slug) as db:
            character = character_service.get(db, character_id)
            if made_for is not None and not _is_same(made_for, character):
                raise NotFound("Character not found")
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with path.open("xb") as output:
                path.chmod(0o600)
                output.write(data)
            changed = character.model_copy(update={"avatar_path": avatar_path})
            shown = character_service.save(db, changed)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    remove_file(settings, slug, character.avatar_path)
    return shown


def remove(
    conn: sqlite3.Connection, settings: Settings, slug: str, character_id: int
) -> CharacterOut:
    with campaign_service.editing(conn, settings, slug) as db:
        character = character_service.get(db, character_id)
        shown = character_service.save(db, character.model_copy(update={"avatar_path": None}))
    remove_file(settings, slug, character.avatar_path)
    return shown


def generate(
    conn: sqlite3.Connection, settings: Settings, slug: str, character_id: int
) -> PaintedOut:
    """Paint a portrait from the appearance on the sheet. This can take minutes."""
    with open_db(campaign_db_path(settings, slug)) as db:
        character = character_service.get(db, character_id)
        bible = bible_service.read(db)
    if not character.visual_prompt:
        raise Conflict("Describe the character under Appearance first")
    painter = illustration_service.get_painter(conn, slug, bible, portrait=True)
    # A colon is not allowed in the id of a turn, so this is never mistaken for one.
    reserved = scene_image_service.drawing(slug, f"avatar:{character_id}")
    with reserved, illustration_service.in_turn():
        painter = painter.with_model()
        request, look, lora = prompt_service.build_portrait_prompt(
            painter.instructions,
            character,
            rating=painter.rating,
            boundaries=bible_brief.boundaries(bible, picture=True),
            mood=painter.mood,
        )
        painter, lora = painter.with_lora(lora)
        prompt = painter.write_portrait(request, look, lora)
        data = painter.paint(prompt, lora)
        shown = store(conn, settings, slug, character_id, data, made_for=character)
    return PaintedOut(**shown.model_dump(), note=painter.note)


# --- Startup and import ------------------------------------------------------


def remove_orphans(campaign: Path) -> int:
    """Delete files that are neither in use nor locked, and return how many. Only safe at
    startup or while holding files_lock."""
    folder = _avatars_dir(campaign)
    if not folder.is_dir():
        return 0
    with open_db(campaign / DB_FILENAME) as db:
        known = {row["avatar_path"] for row in db.execute("SELECT avatar_path FROM characters")}
        known |= {f"{AVATARS_DIRNAME}/{name}" for name in image_locks.filenames(db)}
    removed = 0
    for path in folder.iterdir():
        try:
            _filename.validate_python(path.name)
        except ValidationError:
            continue
        if f"{AVATARS_DIRNAME}/{path.name}" not in known and not path.is_dir():
            path.unlink()
            removed += 1
    return removed


def clear_orphans(settings: Settings, slugs: Iterable[str]) -> None:
    """Remove files that a crash left without a character. Only safe at startup."""
    for slug in slugs:
        try:
            remove_orphans(campaign_dir(settings, slug))
        except (OSError, sqlite3.Error) as exc:
            logger.warning("Could not clean up the portraits of %s: %s", slug, exc)


def check_imported(campaign: Path) -> None:
    """Forget portraits whose file is missing or was not named by this app."""
    with open_db(campaign / DB_FILENAME) as db, transaction(db):
        for character in character_service.read_all(db):
            if character.avatar_path is None:
                continue
            try:
                found = _file_path(campaign, character.avatar_path).is_file()
            except ValidationError:
                found = False
            if not found:
                character_service.save(db, character.model_copy(update={"avatar_path": None}))
    remove_orphans(campaign)
