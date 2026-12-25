from __future__ import annotations

from fastapi import APIRouter, Depends

from app.dependencies import AvailableSlug, GlobalConn, RowId, SettingsDep, require_session
from app.schemas.quest import QuestCreate, QuestEdit, QuestOut
from app.services import campaign_service, quest_service

router = APIRouter(
    prefix="/api/campaigns/{slug}/quests",
    tags=["quests"],
    dependencies=[Depends(require_session)],
)


@router.post("", status_code=201)
def create_quest(
    slug: AvailableSlug, body: QuestCreate, conn: GlobalConn, settings: SettingsDep
) -> QuestOut:
    with campaign_service.editing(conn, settings, slug) as db:
        return quest_service.create(db, **body.model_dump())


@router.patch("/{quest_id}")
def update_quest(
    slug: AvailableSlug,
    quest_id: RowId,
    body: QuestEdit,
    conn: GlobalConn,
    settings: SettingsDep,
) -> QuestOut:
    with campaign_service.editing(conn, settings, slug) as db:
        return quest_service.update(db, quest_id, body.model_dump(exclude_unset=True))


@router.delete("/{quest_id}", status_code=204)
def delete_quest(
    slug: AvailableSlug, quest_id: RowId, conn: GlobalConn, settings: SettingsDep
) -> None:
    with campaign_service.editing(conn, settings, slug) as db:
        quest_service.delete(db, quest_id)
