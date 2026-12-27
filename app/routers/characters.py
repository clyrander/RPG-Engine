from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse

from app.db.campaign_db import campaign_db_path
from app.db.connection import open_db
from app.dependencies import AvailableSlug, GlobalConn, RowId, SettingsDep, require_session
from app.schemas.character import (
    CharacterCreate,
    CharacterOut,
    CharacterUpdate,
    LevelUpOut,
    LevelUpRequest,
    PaintedOut,
)
from app.schemas.scene_image import SceneFilename
from app.services import (
    avatar_service,
    campaign_service,
    character_service,
    combat_service,
    level_service,
    state_service,
)

router = APIRouter(
    prefix="/api/campaigns/{slug}/characters",
    tags=["characters"],
    dependencies=[Depends(require_session)],
)


@router.post("", status_code=201)
def create_character(
    slug: AvailableSlug, body: CharacterCreate, conn: GlobalConn, settings: SettingsDep
) -> CharacterOut:
    with campaign_service.editing(conn, settings, slug) as db:
        return state_service.create_character(db, body.model_dump())


@router.patch("/{character_id}")
def update_character(
    slug: AvailableSlug,
    character_id: RowId,
    body: CharacterUpdate,
    conn: GlobalConn,
    settings: SettingsDep,
) -> CharacterOut:
    with campaign_service.editing(conn, settings, slug) as db:
        return character_service.update(db, character_id, body.model_dump(exclude_unset=True))


@router.delete("/{character_id}", status_code=204)
def delete_character(
    slug: AvailableSlug, character_id: RowId, conn: GlobalConn, settings: SettingsDep
) -> None:
    with campaign_service.editing(conn, settings, slug) as db:
        character = character_service.delete(db, character_id)
        combat_service.remove_character(db, character_id)
    avatar_service.remove_file(settings, slug, character.avatar_path)


@router.get("/{character_id}/level-up")
def get_level_up(
    slug: AvailableSlug, character_id: RowId, settings: SettingsDep
) -> LevelUpOut:
    with open_db(campaign_db_path(settings, slug)) as db:
        return level_service.options(db, character_id)


@router.post("/{character_id}/level-up")
def level_up(
    slug: AvailableSlug,
    character_id: RowId,
    body: LevelUpRequest,
    conn: GlobalConn,
    settings: SettingsDep,
) -> CharacterOut:
    with campaign_service.editing(conn, settings, slug) as db:
        return level_service.apply(db, character_id, body)


# --- Portraits ---------------------------------------------------------------


@router.put("/{character_id}/avatar")
async def upload_avatar(
    slug: AvailableSlug,
    character_id: RowId,
    request: Request,
    conn: GlobalConn,
    settings: SettingsDep,
) -> CharacterOut:
    """Set the portrait to the image sent as the raw request body."""
    data = await request.body()
    return await run_in_threadpool(
        avatar_service.store, conn, settings, slug, character_id, data
    )


@router.post("/{character_id}/avatar")
def generate_avatar(
    slug: AvailableSlug, character_id: RowId, conn: GlobalConn, settings: SettingsDep
) -> PaintedOut:
    """Paint a portrait and wait for it, which can take minutes."""
    return avatar_service.generate(conn, settings, slug, character_id)


@router.delete("/{character_id}/avatar")
def remove_avatar(
    slug: AvailableSlug, character_id: RowId, conn: GlobalConn, settings: SettingsDep
) -> CharacterOut:
    return avatar_service.remove(conn, settings, slug, character_id)


@router.get("/avatars/{filename}")
def get_avatar(
    slug: AvailableSlug, filename: SceneFilename, settings: SettingsDep
) -> FileResponse:
    path = avatar_service.find_file(settings, slug, filename)
    # A new portrait gets a new name, so the browser never has to ask again.
    return FileResponse(
        path, headers={"Cache-Control": "private, max-age=31536000, immutable"}
    )
