from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request

from app.db import global_db
from app.dependencies import GlobalConn, SettingsDep, require_session
from app.schemas.campaigns import CampaignCreate, CampaignOut, CampaignUpdate
from app.services import campaign_service

router = APIRouter(
    prefix="/api/campaigns", tags=["campaigns"], dependencies=[Depends(require_session)]
)


def to_response(request: Request, campaign: dict[str, Any]) -> CampaignOut:
    unavailable = request.app.state.unavailable_campaigns
    return CampaignOut(**campaign, available=campaign["slug"] not in unavailable)


@router.get("")
def list_campaigns(request: Request, conn: GlobalConn) -> list[CampaignOut]:
    return [to_response(request, row) for row in global_db.list_campaigns(conn)]


@router.post("", status_code=201)
def create_campaign(
    body: CampaignCreate, request: Request, conn: GlobalConn, settings: SettingsDep
) -> CampaignOut:
    campaign = campaign_service.create(conn, settings, **body.model_dump())
    return to_response(request, campaign)


@router.get("/{slug}")
def get_campaign(slug: str, request: Request, conn: GlobalConn) -> CampaignOut:
    return to_response(request, campaign_service.require_campaign(conn, slug))


@router.patch("/{slug}")
def update_campaign(
    slug: str, body: CampaignUpdate, request: Request, conn: GlobalConn
) -> CampaignOut:
    changes = body.model_dump(exclude_unset=True)
    return to_response(request, campaign_service.update(conn, slug, changes))


@router.delete("/{slug}", status_code=204)
def delete_campaign(
    slug: str, request: Request, conn: GlobalConn, settings: SettingsDep
) -> None:
    campaign_service.soft_delete(conn, settings, slug)
    request.app.state.unavailable_campaigns.pop(slug, None)
