"""HTML pages. All data is loaded by the scripts through the JSON API."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.responses import Response

from app.config import PROJECT_ROOT
from app.dependencies import SESSION_COOKIE, GlobalConn
from app.services import auth_service

router = APIRouter(include_in_schema=False)
templates = Jinja2Templates(directory=PROJECT_ROOT / "templates")


def _page_or_redirect(request: Request, conn: GlobalConn, page: str) -> Response:
    """Show the page that fits the current state, redirecting to it if needed."""
    if auth_service.get_admin(conn) is None:
        expected = "/setup"
    elif not auth_service.session_is_valid(conn, request.cookies.get(SESSION_COOKIE)):
        expected = "/login"
    else:
        expected = "/"
    if page != expected:
        return RedirectResponse(expected, status_code=303)
    names = {"/": "campaigns.html", "/login": "login.html", "/setup": "setup.html"}
    return templates.TemplateResponse(request, names[page])


@router.get("/")
def campaigns_page(request: Request, conn: GlobalConn) -> Response:
    return _page_or_redirect(request, conn, "/")


@router.get("/login")
def login_page(request: Request, conn: GlobalConn) -> Response:
    return _page_or_redirect(request, conn, "/login")


@router.get("/setup")
def setup_page(request: Request, conn: GlobalConn) -> Response:
    return _page_or_redirect(request, conn, "/setup")
