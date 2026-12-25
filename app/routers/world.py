from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.db.campaign_db import campaign_db_path
from app.db.connection import open_db
from app.dependencies import AvailableSlug, GlobalConn, RowId, SettingsDep, require_session
from app.schemas.world import (
    MAX_VIEW_RADIUS,
    Coordinate,
    LandmarkCreate,
    LandmarkOut,
    LandmarkUpdate,
    PositionUpdate,
    RealmOut,
    RealmUpdate,
    Seed,
    StartTerrain,
    WorldOut,
    WorldPreview,
    WorldSetup,
    WorldUpdate,
)
from app.services import campaign_service, world_service

router = APIRouter(
    prefix="/api/campaigns/{slug}/world",
    tags=["world"],
    dependencies=[Depends(require_session)],
)
# Not below a campaign, as it is used before there is one.
preview_router = APIRouter(
    prefix="/api/world-preview", tags=["world"], dependencies=[Depends(require_session)]
)


@preview_router.get("")
def preview_world(
    terrain: StartTerrain | None = None, seed: Annotated[Seed | None, Query()] = None
) -> WorldPreview:
    """The land around the start of a world. Without a seed, a new one is chosen."""
    return world_service.preview(terrain=terrain, seed=seed)


@router.get("")
def get_world(
    slug: AvailableSlug,
    settings: SettingsDep,
    q: Annotated[Coordinate | None, Query()] = None,
    r: Annotated[Coordinate | None, Query()] = None,
    radius: Annotated[int, Query(ge=1, le=MAX_VIEW_RADIUS)] = MAX_VIEW_RADIUS,
) -> WorldOut:
    """The map around the party, or around another hex."""
    center = None if q is None or r is None else (q, r)
    with open_db(campaign_db_path(settings, slug)) as db:
        # One read transaction, so a turn saved meanwhile is seen fully or not at all.
        db.execute("BEGIN")
        try:
            return world_service.read_view(db, center=center, radius=radius)
        finally:
            db.execute("ROLLBACK")


@router.post("", status_code=201)
def set_up_world(
    slug: AvailableSlug, body: WorldSetup, conn: GlobalConn, settings: SettingsDep
) -> WorldOut:
    with campaign_service.editing(conn, settings, slug) as db:
        world_service.set_up(db, terrain=body.terrain, replace=body.replace)
        return world_service.read_view(db)


@router.patch("")
def update_world(
    slug: AvailableSlug, body: WorldUpdate, conn: GlobalConn, settings: SettingsDep
) -> WorldOut:
    with campaign_service.editing(conn, settings, slug) as db:
        world_service.set_enabled(db, body.enabled)
        return world_service.read_view(db)


@router.post("/position")
def move_party(
    slug: AvailableSlug, body: PositionUpdate, conn: GlobalConn, settings: SettingsDep
) -> WorldOut:
    with campaign_service.editing(conn, settings, slug) as db:
        world_service.move_party(db, (body.q, body.r))
        return world_service.read_view(db)


@router.post("/landmarks", status_code=201)
def create_landmark(
    slug: AvailableSlug, body: LandmarkCreate, conn: GlobalConn, settings: SettingsDep
) -> LandmarkOut:
    with campaign_service.editing(conn, settings, slug) as db:
        return world_service.create_landmark(db, **body.model_dump())


@router.patch("/landmarks/{landmark_id}")
def update_landmark(
    slug: AvailableSlug,
    landmark_id: RowId,
    body: LandmarkUpdate,
    conn: GlobalConn,
    settings: SettingsDep,
) -> LandmarkOut:
    changes = body.model_dump(exclude_unset=True)
    with campaign_service.editing(conn, settings, slug) as db:
        return world_service.update_landmark(db, landmark_id, changes)


@router.delete("/landmarks/{landmark_id}", status_code=204)
def delete_landmark(
    slug: AvailableSlug, landmark_id: RowId, conn: GlobalConn, settings: SettingsDep
) -> None:
    with campaign_service.editing(conn, settings, slug) as db:
        world_service.delete_landmark(db, landmark_id)


@router.patch("/realms/{realm_id}")
def update_realm(
    slug: AvailableSlug,
    realm_id: RowId,
    body: RealmUpdate,
    conn: GlobalConn,
    settings: SettingsDep,
) -> RealmOut:
    changes = body.model_dump(exclude_unset=True)
    with campaign_service.editing(conn, settings, slug) as db:
        return world_service.update_realm(db, realm_id, changes)
