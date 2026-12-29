"""FastAPI application factory."""

from __future__ import annotations

import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException
from starlette.responses import Response
from starlette.staticfiles import StaticFiles

from app.config import RESOURCE_ROOT, Settings, load_settings
from app.db import global_db
from app.db.campaign_db import migrate_all
from app.db.connection import open_db
from app.errors import AppError
from app.middleware import SecurityMiddleware, error_response
from app.routers import (
    ambience,
    auth,
    blueprints,
    campaigns,
    characters,
    combat,
    game,
    images,
    pages,
    quests,
    relationships,
    rules,
    transfer,
    world,
)
from app.routers import settings as settings_router
from app.services import (
    auth_service,
    avatar_service,
    campaign_service,
    image_draft_service,
    scene_image_service,
)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = app.state.settings
    # Breaker on. If the lights dim, that is ambience.
    settings.ensure_directories()
    campaign_service.clear_tmp(settings)
    global_db.init_global_db(settings)
    with open_db(settings.global_db_path) as conn:
        slugs = [row["slug"] for row in global_db.list_campaigns(conn)]
        needs_setup = auth_service.get_admin(conn) is None

    unavailable = migrate_all(settings, slugs)
    app.state.unavailable_campaigns = unavailable
    available = [slug for slug in slugs if slug not in unavailable]
    scene_image_service.clear_orphans(settings, available)
    avatar_service.clear_orphans(settings, available)
    image_draft_service.release_all(settings, available)
    app.state.setup_token = secrets.token_urlsafe(24) if needs_setup else None
    if needs_setup:
        print(
            f"\nFirst run: open {settings.public_origin}/setup\n"
            f"Setup token: {app.state.setup_token}\n",
            flush=True,
        )
    yield


async def handle_app_error(_: Request, exc: AppError) -> Response:
    response = error_response(exc.status_code, exc.code, exc.message)
    response.headers.update(exc.headers or {})
    return response


async def handle_http_error(_: Request, exc: HTTPException) -> Response:
    response = error_response(exc.status_code, "http_error", str(exc.detail))
    response.headers.update(exc.headers or {})
    return response


async def handle_validation_error(_: Request, exc: RequestValidationError) -> Response:
    # Name the field but never echo the submitted value: it may be a password.
    # As a list too, so that a form can show each problem beside its field.
    issues = [
        {"path": ".".join(str(part) for part in error["loc"][1:]), "message": error["msg"]}
        for error in exc.errors()
    ]
    message = "; ".join(f"{issue['path'] or 'body'}: {issue['message']}" for issue in issues)
    return error_response(422, "validation_error", message, issues=issues)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    app = FastAPI(
        title="RPG Engine v2",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.settings = settings

    app.add_middleware(SecurityMiddleware, settings=settings)
    app.add_exception_handler(AppError, handle_app_error)
    app.add_exception_handler(HTTPException, handle_http_error)
    app.add_exception_handler(RequestValidationError, handle_validation_error)

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(auth.router)
    app.include_router(blueprints.router)
    app.include_router(campaigns.router)
    app.include_router(transfer.router)
    app.include_router(game.router)
    app.include_router(characters.router)
    app.include_router(combat.router)
    app.include_router(relationships.router)
    app.include_router(quests.router)
    app.include_router(world.router)
    app.include_router(world.preview_router)
    app.include_router(rules.router)
    app.include_router(ambience.router)
    app.include_router(settings_router.router)
    app.include_router(images.router)
    app.include_router(pages.router)
    app.mount("/static", StaticFiles(directory=RESOURCE_ROOT / "static"), name="static")
    return app
