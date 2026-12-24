"""Shared FastAPI dependencies."""

from __future__ import annotations

import ipaddress
import sqlite3
from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, Path, Request

from app.config import Settings
from app.db.connection import open_db
from app.errors import CampaignUnavailable, NotAuthenticated
from app.services import auth_service, campaign_service

SESSION_COOKIE = "rpg_session"

RowId = Annotated[int, Path(ge=1, le=2**63 - 1)]


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


SettingsDep = Annotated[Settings, Depends(get_settings)]


def get_global_conn(settings: SettingsDep) -> Iterator[sqlite3.Connection]:
    with open_db(settings.global_db_path) as conn:
        yield conn


GlobalConn = Annotated[sqlite3.Connection, Depends(get_global_conn)]


def require_session(request: Request, conn: GlobalConn) -> str:
    """Return the current session token or reject the request."""
    token = request.cookies.get(SESSION_COOKIE)
    if not token or not auth_service.session_is_valid(conn, token):
        raise NotAuthenticated("Sign in to continue")
    return token


SessionToken = Annotated[str, Depends(require_session)]


def get_available_slug(slug: str, request: Request, conn: GlobalConn) -> str:
    """The slug from the path, if that campaign exists and its database loaded."""
    campaign_service.require_campaign(conn, slug)
    if slug in request.app.state.unavailable_campaigns:
        raise CampaignUnavailable("This campaign could not be loaded; see the server log")
    return slug


AvailableSlug = Annotated[str, Depends(get_available_slug)]


def get_client_ip(request: Request, settings: SettingsDep) -> str:
    """The client address, believing X-Forwarded-For only from trusted proxies.

    The header is read right to left: entries left of the first untrusted address
    are supplied by the client and may be forged.
    """
    peer = request.client.host if request.client else "unknown"

    def is_trusted(value: str) -> bool:
        try:
            address = ipaddress.ip_address(value)
        except ValueError:
            return False
        return any(address in network for network in settings.trusted_proxies)

    current = peer
    forwarded = ",".join(request.headers.getlist("x-forwarded-for")).split(",")
    while is_trusted(current) and forwarded:
        candidate = forwarded.pop().strip()
        try:
            current = str(ipaddress.ip_address(candidate))
        except ValueError:
            break
    return current


ClientIp = Annotated[str, Depends(get_client_ip)]
