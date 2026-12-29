"""Campaign export and import as .zip files. Imported archives are untrusted."""

from __future__ import annotations

import logging
import os
import sqlite3
import stat
import tempfile
import zipfile
import zlib
from contextlib import closing
from pathlib import Path, PurePosixPath
from typing import Any

from pydantic import ValidationError

from app.config import MIB, Settings
from app.db.campaign_db import (
    ASSETS_DIRNAME,
    DB_FILENAME,
    campaign_dir,
    migrate_campaign,
)
from app.db.connection import connect, open_db, snapshot, utc_now
from app.db.migrations import CAMPAIGN_MIGRATIONS, schema_version
from app.errors import InvalidArchive, MigrationError
from app.schemas.campaigns import ExportManifest
from app.schemas.common import MATURE_RATINGS
from app.services import (
    avatar_service,
    bible_service,
    campaign_service,
    character_service,
    combat_service,
    image_draft_service,
    image_locks,
    memory_service,
    notebook_service,
    quest_service,
    relationship_service,
    scene_image_service,
    world_service,
)
from app.services.image_files import IMAGE_EXTENSIONS, SIGNATURE_BYTES, image_matches

logger = logging.getLogger(__name__)

MANIFEST_FILENAME = "manifest.json"
MAX_MANIFEST_BYTES = 64 * 1024
MAX_NAME_BYTES = 512
MAX_SEGMENT_BYTES = 200
# Small files can compress extremely well without being a zip bomb.
RATIO_CHECK_MIN_BYTES = 10 * MIB
COPY_CHUNK = 1 * MIB
ALLOWED_COMPRESSION = {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}


# --- Export ------------------------------------------------------------------


def export_campaign(conn: sqlite3.Connection, settings: Settings, slug: str) -> Path:
    """Build the zip in the temp folder. The caller deletes it after sending."""
    handle, name = tempfile.mkstemp(prefix="export_", suffix=".zip", dir=settings.tmp_dir)
    os.close(handle)
    output = Path(name)
    try:
        with (
            campaign_service.files_lock,
            campaign_service.staging_dir(settings) as staging,
        ):
            campaign = campaign_service.require_campaign(conn, slug)
            source = campaign_dir(settings, slug)
            db_copy = staging / DB_FILENAME
            snapshot(source / DB_FILENAME, db_copy)
            with open_db(db_copy) as copy:
                version = schema_version(copy)
            manifest = ExportManifest(
                slug=slug,
                display_name=campaign["display_name"],
                description=campaign["description"],
                system_tag=campaign["system_tag"],
                mature=campaign["content_rating"] in MATURE_RATINGS,
                content_rating=campaign["content_rating"],
                exported_at=utc_now(),
                schema_version=version,
            )
            with zipfile.ZipFile(
                output, "w", zipfile.ZIP_DEFLATED, strict_timestamps=False
            ) as archive:
                archive.writestr(MANIFEST_FILENAME, manifest.model_dump_json(indent=2))
                archive.write(db_copy, DB_FILENAME)
                _write_assets(archive, source)
    except BaseException:
        output.unlink(missing_ok=True)
        raise
    return output


def _write_assets(archive: zipfile.ZipFile, source: Path) -> None:
    for path in sorted((source / ASSETS_DIRNAME).rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        if path.suffix.lower() not in IMAGE_EXTENSIONS:
            logger.warning("Not exporting unsupported asset: %s", path.name)
            continue
        # Images are already compressed.
        archive.write(path, path.relative_to(source).as_posix(), zipfile.ZIP_STORED)


# --- Import ------------------------------------------------------------------


def _check_name(name: str) -> None:
    """Zip Slip protection: accept only plain relative paths we expect."""
    if (
        not name.isprintable()
        or "\\" in name
        or ":" in name
        or name.startswith("/")
        or len(name.encode("utf-8", "surrogatepass")) > MAX_NAME_BYTES
    ):
        raise InvalidArchive("The archive contains an unsafe path")
    segments = name.removesuffix("/").split("/")
    if any(
        segment in {"", ".", ".."}
        or len(segment.encode("utf-8", "surrogatepass")) > MAX_SEGMENT_BYTES
        for segment in segments
    ):
        raise InvalidArchive("The archive contains an unsafe path")

    if name in {MANIFEST_FILENAME, DB_FILENAME}:
        return
    if segments[0] != ASSETS_DIRNAME:
        raise InvalidArchive(f"Unexpected file in archive: {name}")
    if name.endswith("/"):
        return
    if len(segments) < 2 or PurePosixPath(name).suffix.lower() not in IMAGE_EXTENSIONS:
        raise InvalidArchive(f"File type not allowed: {name}")


def _checked_entries(
    archive: zipfile.ZipFile, settings: Settings
) -> dict[str, zipfile.ZipInfo]:
    """Validate every entry before anything is extracted."""
    infos = archive.infolist()
    if len(infos) > settings.max_import_files:
        raise InvalidArchive("The archive contains too many files")

    seen: set[str] = set()
    files: dict[str, zipfile.ZipInfo] = {}
    for info in infos:
        # orig_filename is the raw name; filename has been altered by zipfile.
        name = info.orig_filename
        _check_name(name)
        key = name.removesuffix("/")
        if key in seen:
            raise InvalidArchive(f"Duplicate file in archive: {name}")
        seen.add(key)

        is_directory = name.endswith("/")
        file_type = stat.S_IFMT(info.external_attr >> 16)
        if file_type not in {0, stat.S_IFDIR if is_directory else stat.S_IFREG}:
            raise InvalidArchive("The archive contains a link or special file")
        if info.flag_bits & 0x1:
            raise InvalidArchive("Encrypted archives are not supported")
        if info.compress_type not in ALLOWED_COMPRESSION:
            raise InvalidArchive("The archive uses an unsupported compression method")
        if not is_directory:
            files[name] = info

    if any(str(parent) in files for name in files for parent in PurePosixPath(name).parents):
        raise InvalidArchive("The archive uses the same path as a file and a folder")
    if not {MANIFEST_FILENAME, DB_FILENAME} <= files.keys():
        raise InvalidArchive("The archive must contain manifest.json and campaign.db")
    if files[MANIFEST_FILENAME].file_size > MAX_MANIFEST_BYTES:
        raise InvalidArchive("manifest.json is too large")

    total = sum(info.file_size for info in files.values())
    compressed = sum(info.compress_size for info in files.values())
    if total > settings.max_uncompressed_bytes:
        raise InvalidArchive("The archive is too large when uncompressed")
    if (
        total > RATIO_CHECK_MIN_BYTES
        and total > max(compressed, 1) * settings.max_compression_ratio
    ):
        raise InvalidArchive("The archive has a suspicious compression ratio")
    return files


def _extract(
    archive: zipfile.ZipFile,
    files: dict[str, zipfile.ZipInfo],
    target: Path,
    max_bytes: int,
) -> None:
    written = 0
    for name, info in files.items():
        if name == MANIFEST_FILENAME:
            continue
        destination = target.joinpath(*name.split("/"))
        destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with archive.open(info) as source, destination.open("xb") as output:
            first = True
            while chunk := source.read(COPY_CHUNK):
                if first and name != DB_FILENAME:
                    header = chunk[:SIGNATURE_BYTES]
                    if not image_matches(destination.suffix.lower(), header):
                        raise InvalidArchive(f"Not a valid image: {name}")
                first = False
                # Declared sizes can lie, so count the real bytes as well.
                written += len(chunk)
                if written > max_bytes:
                    raise InvalidArchive("The archive is too large when uncompressed")
                output.write(chunk)
            if first:
                raise InvalidArchive(f"Empty file in archive: {name}")
        destination.chmod(0o600)


def _schema_objects(conn: sqlite3.Connection) -> set[tuple[Any, ...]]:
    """Everything in the schema except SQLite's own bookkeeping."""
    return {
        tuple(row)
        for row in conn.execute("SELECT type, name, tbl_name, sql FROM sqlite_master")
        if not (row[0] == "index" and row[3] is None)
        and row[1] not in {"sqlite_sequence", "sqlite_stat1", "sqlite_stat4"}
    }


def _check_database(path: Path, manifest: ExportManifest) -> None:
    """Accept only an intact database with exactly the schema our migrations make.

    This also rules out triggers, views and virtual tables that could act later.
    """
    try:
        with closing(connect(path)) as conn:
            conn.execute("PRAGMA cell_size_check = ON")
            version = schema_version(conn)
            if version > len(CAMPAIGN_MIGRATIONS):
                raise InvalidArchive("The campaign was made with a newer app version")
            if version < 1 or version != manifest.schema_version:
                raise InvalidArchive("The campaign database version is invalid")
            with closing(sqlite3.connect(":memory:")) as reference:
                for migration in CAMPAIGN_MIGRATIONS[:version]:
                    for statement in migration:
                        reference.execute(statement)
                if _schema_objects(conn) != _schema_objects(reference):
                    raise InvalidArchive("The campaign database has an unexpected schema")
            if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise InvalidArchive("The campaign database is damaged")
            if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise InvalidArchive("The campaign database is inconsistent")
    except sqlite3.Error as exc:
        raise InvalidArchive("campaign.db is not a valid database") from exc


def _check_characters(path: Path) -> None:
    """The schema cannot check the JSON in a sheet, and a bad one would break every turn."""
    try:
        with open_db(path) as conn:
            character_service.check_all(conn)
    except (ValueError, sqlite3.Error) as exc:
        raise InvalidArchive("The campaign contains an invalid character") from exc


def _check_combat(path: Path) -> None:
    """The schema cannot check the JSON of a fight, and a bad one would break every turn."""
    try:
        with open_db(path) as conn:
            combat_service.check_all(conn)
    except (ValueError, sqlite3.Error) as exc:
        raise InvalidArchive("The campaign contains an invalid fight") from exc


def _check_relationships(path: Path) -> None:
    """The schema cannot check names and texts, and a bad one would break every turn."""
    try:
        with open_db(path) as conn:
            relationship_service.check_all(conn)
    except (ValueError, sqlite3.Error) as exc:
        raise InvalidArchive("The campaign contains an invalid relationship") from exc


def _check_story(path: Path) -> None:
    """The schema cannot check titles and notes, and a bad one would break every turn."""
    try:
        with open_db(path) as conn:
            quest_service.check_all(conn)
            memory_service.check_all(conn)
            notebook_service.check_all(conn)
    except (ValueError, sqlite3.Error) as exc:
        raise InvalidArchive(
            "The campaign contains an invalid quest, summary or notebook"
        ) from exc


def _check_bible(path: Path) -> None:
    """The schema cannot check the JSON of the bible, which can come from anyone."""
    try:
        with open_db(path) as conn:
            bible_service.check_all(conn)
    except (ValueError, sqlite3.Error) as exc:
        raise InvalidArchive("The campaign contains an invalid campaign bible") from exc


def _check_world(path: Path) -> None:
    """The schema cannot check names and kinds, and a bad one would break every turn."""
    try:
        with open_db(path) as conn:
            world_service.check_all(conn)
    except (ValueError, sqlite3.Error) as exc:
        raise InvalidArchive("The campaign contains an invalid world") from exc


def _check_scene_images(campaign: Path) -> None:
    """The schema cannot check filenames, which must not point outside the folder."""
    try:
        # First, as removing orphans reads the locks.
        image_locks.check_imported(campaign)
        scene_image_service.check_imported(campaign)
        image_draft_service.check_imported(campaign)
    except (ValueError, sqlite3.Error) as exc:
        raise InvalidArchive("The campaign contains an invalid scene image") from exc


def import_campaign(
    conn: sqlite3.Connection, settings: Settings, upload: Path
) -> tuple[dict[str, Any], bool]:
    """Validate, migrate and install an uploaded zip as a new campaign.

    Mature content is a choice for the player to make, so it is always off in the new
    campaign. Also returns whether it was on in the old one. The bible keeps its own rating,
    which only says what its author had in mind.
    """
    with campaign_service.staging_dir(settings) as staging:
        staged = staging / "campaign"
        (staged / ASSETS_DIRNAME).mkdir(mode=0o700, parents=True)
        try:
            with zipfile.ZipFile(upload) as archive:
                files = _checked_entries(archive, settings)
                manifest = ExportManifest.model_validate_json(
                    archive.read(files[MANIFEST_FILENAME])
                )
                _extract(archive, files, staged, settings.max_uncompressed_bytes)
        except ValidationError as exc:
            raise InvalidArchive("manifest.json is invalid") from exc
        except (
            zipfile.BadZipFile,
            zlib.error,
            EOFError,
            NotImplementedError,
            UnicodeError,
        ) as exc:
            raise InvalidArchive("The file is not a valid zip archive") from exc

        _check_database(staged / DB_FILENAME, manifest)
        try:
            migrate_campaign(staged / DB_FILENAME)
        except MigrationError as exc:
            raise InvalidArchive("The campaign database could not be upgraded") from exc
        _check_characters(staged / DB_FILENAME)
        _check_combat(staged / DB_FILENAME)
        _check_relationships(staged / DB_FILENAME)
        _check_story(staged / DB_FILENAME)
        _check_bible(staged / DB_FILENAME)
        _check_world(staged / DB_FILENAME)
        _check_scene_images(staged)
        avatar_service.check_imported(staged)

        was_mature = manifest.rating in MATURE_RATINGS
        campaign = campaign_service.install(
            conn,
            settings,
            staged,
            base_slug=manifest.slug,
            display_name=manifest.display_name,
            description=manifest.description,
            system_tag=manifest.system_tag,
            content_rating="general" if was_mature else manifest.rating,
        )
        return campaign, was_mature
