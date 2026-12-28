"""Environment-driven settings."""

from __future__ import annotations

import ipaddress
import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

PROJECT_ROOT = Path(__file__).resolve().parent.parent
# Read-only files shipped with the app. PyInstaller unpacks them to sys._MEIPASS.
RESOURCE_ROOT = Path(getattr(sys, "_MEIPASS", PROJECT_ROOT))
# Where .env and a relative RPG_DATA_DIR are found. When bundled, this is the folder of the
# executable, as sys._MEIPASS may be a temporary folder that is deleted on exit.
RUNTIME_ROOT = (
    Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else PROJECT_ROOT
)
MIB = 1024 * 1024

IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    host: str = "127.0.0.1"
    port: int = 8000
    public_origin: str = "http://localhost:8000"
    cookie_secure: bool = True
    trusted_proxies: tuple[IPNetwork, ...] = ()
    max_upload_bytes: int = 500 * MIB
    max_uncompressed_bytes: int = 2048 * MIB
    max_import_files: int = 5000
    max_compression_ratio: int = 200
    max_json_body_bytes: int = 1 * MIB
    session_days: int = 30
    log_level: str = "INFO"

    @property
    def global_db_path(self) -> Path:
        return self.data_dir / "global.db"

    @property
    def campaigns_dir(self) -> Path:
        return self.data_dir / "campaigns"

    @property
    def backups_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def trash_dir(self) -> Path:
        return self.data_dir / "trash"

    @property
    def tmp_dir(self) -> Path:
        return self.data_dir / "tmp"

    def ensure_directories(self) -> None:
        """Create the data tree, readable by the owner only."""
        for path in (
            self.data_dir,
            self.campaigns_dir,
            self.backups_dir,
            self.trash_dir,
            self.tmp_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)
            path.chmod(0o700)


def _bool(value: str, name: str) -> bool:
    lowered = value.strip().lower()
    if lowered in {"1", "true", "yes", "on"}:
        return True
    if lowered in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be true or false, got {value!r}")


def _positive_int(env: Mapping[str, str], name: str, default: int) -> int:
    value = int(env.get(name) or default)
    if value <= 0:
        raise ValueError(f"{name} must be positive")
    return value


def _log_level(value: str) -> str:
    level = value.strip().upper()
    if level not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
        raise ValueError(f"RPG_LOG_LEVEL must be DEBUG, INFO, WARNING or ERROR, got {value!r}")
    return level


def _origin(value: str) -> str:
    parts = urlsplit(value.strip().rstrip("/"))
    if parts.scheme not in {"http", "https"} or not parts.netloc or parts.path:
        raise ValueError("RPG_PUBLIC_ORIGIN must look like https://example.com")
    return f"{parts.scheme}://{parts.netloc}".lower()


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    if env is None:
        from dotenv import load_dotenv

        load_dotenv(RUNTIME_ROOT / ".env")
        env = os.environ

    data_dir = Path(env.get("RPG_DATA_DIR") or "data").expanduser()
    if not data_dir.is_absolute():
        data_dir = RUNTIME_ROOT / data_dir
    port = _positive_int(env, "RPG_PORT", 8000)

    return Settings(
        data_dir=data_dir.resolve(),
        host=env.get("RPG_HOST") or "127.0.0.1",
        port=port,
        public_origin=_origin(env.get("RPG_PUBLIC_ORIGIN") or f"http://localhost:{port}"),
        cookie_secure=_bool(env.get("RPG_COOKIE_SECURE") or "true", "RPG_COOKIE_SECURE"),
        trusted_proxies=tuple(
            ipaddress.ip_network(item.strip(), strict=False)
            for item in (env.get("RPG_TRUSTED_PROXIES") or "").split(",")
            if item.strip()
        ),
        max_upload_bytes=_positive_int(env, "RPG_MAX_UPLOAD_MB", 500) * MIB,
        max_uncompressed_bytes=_positive_int(env, "RPG_MAX_UNCOMPRESSED_MB", 2048) * MIB,
        max_import_files=_positive_int(env, "RPG_MAX_IMPORT_FILES", 5000),
        log_level=_log_level(env.get("RPG_LOG_LEVEL") or "INFO"),
    )
