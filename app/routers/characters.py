from __future__ import annotations

from fastapi import APIRouter, Depends

from app.dependencies import AvailableSlug, GlobalConn, RowId, SettingsDep, require_session
from app.schemas.character import CharacterCreate, CharacterOut, CharacterUpdate
from app.services import campaign_service, character_service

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
