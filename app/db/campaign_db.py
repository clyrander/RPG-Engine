"""Per-campaign databases: paths, creation and migration."""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from pathlib import Path

from app.config import Settings
from app.db.connection import open_db
from app.db.migrations import CAMPAIGN_MIGRATIONS, migrate
from app.errors import MigrationError

logger = logging.getLogger(__name__)

DB_FILENAME = "campaign.db"
ASSETS_DIRNAME = "assets"
SLUG_PATTERN = re.compile(r"[a-z0-9][a-z0-9_]{0,62}")


def is_valid_slug(slug: str) -> bool:
    return SLUG_PATTERN.fullmatch(slug) is not None


def campaign_dir(settings: Settings, slug: str) -> Path:
    """The only place a slug becomes a path, so it is always validated here."""
    if not is_valid_slug(slug):
        raise ValueError(f"Invalid campaign slug: {slug!r}")
    return settings.campaigns_dir / slug


def campaign_db_path(settings: Settings, slug: str) -> Path:
    return campaign_dir(settings, slug) / DB_FILENAME


def create_campaign_files(directory: Path) -> None:
    """Create a new campaign database and assets folder inside directory."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    (directory / ASSETS_DIRNAME).mkdir(mode=0o700)
    migrate_campaign(directory / DB_FILENAME, create=True)


def migrate_campaign(
    path: Path, *, backup_dir: Path | None = None, create: bool = False
) -> int:
    version = migrate(path, CAMPAIGN_MIGRATIONS, backup_dir=backup_dir, create=create)
    path.chmod(0o600)
    with open_db(path) as conn:
        conn.execute("PRAGMA journal_mode = WAL")
    return version


def migrate_all(settings: Settings, slugs: Iterable[str]) -> dict[str, str]:
    """Migrate every campaign, returning {slug: error} for those that failed.

    One damaged campaign must not stop the others from loading.
    """
    failures: dict[str, str] = {}
    for slug in slugs:
        try:
            migrate_campaign(
                campaign_db_path(settings, slug), backup_dir=settings.backups_dir
            )
        except (MigrationError, ValueError) as exc:
            logger.error("Campaign %s is unavailable: %s", slug, exc)
            failures[slug] = str(exc)
    return failures
