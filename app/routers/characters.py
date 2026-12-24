from __future__ import annotations

from fastapi import APIRouter, Depends

from app.db.campaign_db import campaign_db_path
from app.db.connection import open_db
from app.dependencies import AvailableSlug, GlobalConn, RowId, SettingsDep, require_session
from app.schemas.character import (
    CharacterCreate,
    CharacterOut,
    CharacterUpdate,
    LevelUpOut,
    LevelUpRequest,
)
from app.services import campaign_service, character_service, level_service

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
        return character_service.create(db, body.model_dump())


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
        character_service.delete(db, character_id)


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
