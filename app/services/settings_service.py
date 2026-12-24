"""LLM settings in global.db. API keys never leave this module unmasked, except
through get_connection() for the LLM client."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from app.db import global_db
from app.db.connection import transaction
from app.errors import Conflict
from app.schemas.settings import ApiKeyStatus, Provider, SettingsOut

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULTS = {
    "llm_provider": "openrouter",
    "llm_model": "",
    "prompt_translator_provider": "openrouter",
    "prompt_translator_model": "",
    "custom_base_url": "",
}
# Shorter keys are not hinted at: four characters would be too much of them.
MIN_LENGTH_FOR_HINT = 12


@dataclass(frozen=True)
class LlmConnection:
    provider: Provider
    base_url: str
    api_key: str | None = field(repr=False)


def _mask(key: str | None) -> ApiKeyStatus:
    if not key:
        return ApiKeyStatus(configured=False)
    hint = key[-4:] if len(key) >= MIN_LENGTH_FOR_HINT else None
    return ApiKeyStatus(configured=True, last_four=hint)


def _server(url: str) -> tuple[str, str | None, int | None]:
    parts = urlsplit(url)
    port = parts.port or {"http": 80, "https": 443}.get(parts.scheme)
    return parts.scheme, parts.hostname, port


def read(conn: sqlite3.Connection) -> SettingsOut:
    stored = global_db.read_settings(conn)
    return SettingsOut(
        **{name: stored.get(name, default) for name, default in DEFAULTS.items()},
        openrouter_api_key=_mask(stored.get("openrouter_api_key")),
        custom_api_key=_mask(stored.get("custom_api_key")),
    )


def update(conn: sqlite3.Connection, changes: dict[str, str | None]) -> SettingsOut:
    with transaction(conn):
        old_url = global_db.read_settings(conn).get("custom_base_url", "")
        new_url = changes.get("custom_base_url", old_url) or ""
        # Never send a key saved for one server to another.
        if old_url and _server(old_url) != _server(new_url):
            changes = {"custom_api_key": None, **changes}
        global_db.write_settings(conn, changes)
    return read(conn)


def get_connection(conn: sqlite3.Connection, provider: Provider) -> LlmConnection:
    stored = global_db.read_settings(conn)
    if provider == "openrouter":
        base_url = OPENROUTER_BASE_URL
    else:
        base_url = stored.get("custom_base_url", "")
        if not base_url:
            raise Conflict("Save the address of the custom provider in Settings first")
    return LlmConnection(provider, base_url, stored.get(f"{provider}_api_key"))


def get_dungeon_master(conn: sqlite3.Connection) -> tuple[LlmConnection, str]:
    """The connection and model that play the DM, or an error saying what is missing."""
    settings = read(conn)
    if not settings.llm_model:
        raise Conflict("Choose a Dungeon Master model in Settings first")
    connection = get_connection(conn, settings.llm_provider)
    if connection.provider == "openrouter" and not connection.api_key:
        raise Conflict("Save your OpenRouter API key in Settings first")
    return connection, settings.llm_model
