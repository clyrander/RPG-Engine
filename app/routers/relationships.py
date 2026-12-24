from __future__ import annotations

from fastapi import APIRouter, Depends

from app.dependencies import AvailableSlug, GlobalConn, RowId, SettingsDep, require_session
from app.schemas.relationship import (
    EventCreate,
    RelationshipCreate,
    RelationshipOut,
    RelationshipScore,
)
from app.services import campaign_service, relationship_service

router = APIRouter(
    prefix="/api/campaigns/{slug}/relationships",
    tags=["relationships"],
    dependencies=[Depends(require_session)],
)


@router.post("", status_code=201)
def create_relationship(
    slug: AvailableSlug, body: RelationshipCreate, conn: GlobalConn, settings: SettingsDep
) -> RelationshipOut:
    with campaign_service.editing(conn, settings, slug) as db:
        return relationship_service.create(db, **body.model_dump())


@router.patch("/{relationship_id}")
def update_relationship(
    slug: AvailableSlug,
    relationship_id: RowId,
    body: RelationshipScore,
    conn: GlobalConn,
    settings: SettingsDep,
) -> RelationshipOut:
    with campaign_service.editing(conn, settings, slug) as db:
        return relationship_service.set_score(db, relationship_id, body.score)


@router.delete("/{relationship_id}", status_code=204)
def delete_relationship(
    slug: AvailableSlug, relationship_id: RowId, conn: GlobalConn, settings: SettingsDep
) -> None:
    with campaign_service.editing(conn, settings, slug) as db:
        relationship_service.delete(db, relationship_id)


@router.post("/{relationship_id}/events", status_code=201)
def create_event(
    slug: AvailableSlug,
    relationship_id: RowId,
    body: EventCreate,
    conn: GlobalConn,
    settings: SettingsDep,
) -> RelationshipOut:
    with campaign_service.editing(conn, settings, slug) as db:
        return relationship_service.create_event(db, relationship_id, **body.model_dump())


@router.delete("/{relationship_id}/events/{event_id}", status_code=204)
def delete_event(
    slug: AvailableSlug,
    relationship_id: RowId,
    event_id: RowId,
    conn: GlobalConn,
    settings: SettingsDep,
) -> None:
    with campaign_service.editing(conn, settings, slug) as db:
        relationship_service.delete_event(db, relationship_id, event_id)
