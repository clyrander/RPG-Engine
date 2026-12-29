"""HTML pages. All data is loaded by the scripts through the JSON API."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.responses import Response

from app.config import RESOURCE_ROOT
from app.db import global_db
from app.dependencies import SESSION_COOKIE, GlobalConn
from app.services import auth_service

router = APIRouter(include_in_schema=False)
templates = Jinja2Templates(directory=RESOURCE_ROOT / "templates")


def _page_or_redirect(
    request: Request, conn: GlobalConn, page: str, *, slug: str | None = None
) -> Response:
    """Show the page if it fits the current state, or redirect to one that does."""
    if auth_service.get_admin(conn) is None:
        allowed = {"/setup": "setup.html"}
    elif not auth_service.session_is_valid(conn, request.cookies.get(SESSION_COOKIE)):
        allowed = {"/login": "login.html"}
    else:
        allowed = {
            "/": "campaigns.html",
            "/campaigns/new": "new_campaign.html",
            "/settings": "settings.html",
            "/gallery": "gallery.html",
            "/play": "game.html",
            # The steps after the account, also after a reload.
            "/setup": "setup.html",
        }
    unknown_campaign = slug is not None and global_db.get_campaign(conn, slug) is None
    if page not in allowed or unknown_campaign:
        return RedirectResponse(next(iter(allowed)), status_code=303)
    return templates.TemplateResponse(request, allowed[page])


@router.get("/")
def campaigns_page(request: Request, conn: GlobalConn) -> Response:
    return _page_or_redirect(request, conn, "/")


@router.get("/campaigns/new")
def new_campaign_page(request: Request, conn: GlobalConn) -> Response:
    return _page_or_redirect(request, conn, "/campaigns/new")


@router.get("/settings")
def settings_page(request: Request, conn: GlobalConn) -> Response:
    return _page_or_redirect(request, conn, "/settings")


@router.get("/gallery")
def gallery_page(request: Request, conn: GlobalConn) -> Response:
    return _page_or_redirect(request, conn, "/gallery")


@router.get("/play/{slug}")
def game_page(slug: str, request: Request, conn: GlobalConn) -> Response:
    return _page_or_redirect(request, conn, "/play", slug=slug)


@router.get("/login")
def login_page(request: Request, conn: GlobalConn) -> Response:
    return _page_or_redirect(request, conn, "/login")


@router.get("/setup")
def setup_page(request: Request, conn: GlobalConn) -> Response:
    return _page_or_redirect(request, conn, "/setup")
