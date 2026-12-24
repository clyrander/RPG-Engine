from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Response

from app.dependencies import AvailableSlug, GlobalConn, SettingsDep, require_session
from app.schemas.game import TurnOut, TurnPage, TurnRequest
from app.services import campaign_service, log_service, turn_service

router = APIRouter(
    prefix="/api/campaigns/{slug}", tags=["game"], dependencies=[Depends(require_session)]
)


@router.get("/turns")
def list_turns(
    slug: AvailableSlug,
    settings: SettingsDep,
    before: Annotated[int | None, Query(ge=1, le=2**63 - 1)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> TurnPage:
    return turn_service.list_turns(settings, slug, before=before, limit=limit)


@router.post("/turns")
def play_turn(
    slug: AvailableSlug, body: TurnRequest, conn: GlobalConn, settings: SettingsDep
) -> TurnOut:
    """Play a turn and wait for the answer, which can take minutes."""
    return turn_service.play_turn(
        conn, settings, slug, client_turn_id=body.client_turn_id, text=body.text
    )


@router.get("/log")
def download_log(
    slug: AvailableSlug,
    conn: GlobalConn,
    settings: SettingsDep,
    log_format: Annotated[Literal["md", "json"], Query(alias="format")] = "md",
) -> Response:
    campaign = campaign_service.require_campaign(conn, slug)
    if log_format == "json":
        content = log_service.json_log(settings, campaign)
        media_type = "application/json"
    else:
        content = log_service.markdown_log(settings, campaign)
        media_type = "text/markdown"
    filename = f"{slug}_log_{datetime.now(UTC):%Y%m%d}.{log_format}"
    return Response(
        content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
