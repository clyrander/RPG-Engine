from __future__ import annotations

import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from app.dependencies import GlobalConn, SettingsDep, require_session
from app.errors import CampaignUnavailable
from app.routers.campaigns import to_response
from app.schemas.campaigns import CampaignOut
from app.services import campaign_service, export_service

router = APIRouter(
    prefix="/api/campaigns", tags=["transfer"], dependencies=[Depends(require_session)]
)


@router.get("/{slug}/export")
def export_campaign(
    slug: str, request: Request, conn: GlobalConn, settings: SettingsDep
) -> FileResponse:
    campaign_service.require_campaign(conn, slug)
    if slug in request.app.state.unavailable_campaigns:
        raise CampaignUnavailable("This campaign could not be loaded; see the server log")
    path = export_service.export_campaign(conn, settings, slug)
    return FileResponse(
        path,
        media_type="application/zip",
        filename=f"{slug}_{datetime.now(UTC):%Y%m%d}.zip",
        background=BackgroundTask(path.unlink, missing_ok=True),
    )


@router.post("/import", status_code=201)
async def import_campaign(
    request: Request, conn: GlobalConn, settings: SettingsDep
) -> CampaignOut:
    """Import a zip sent as the raw request body.

    A multipart form would be parsed before the session check, letting anonymous
    clients fill the disk. The middleware enforces the size limit as bytes arrive.
    """
    handle, name = tempfile.mkstemp(prefix="upload_", suffix=".zip", dir=settings.tmp_dir)
    upload = Path(name)
    try:
        with os.fdopen(handle, "wb") as output:
            async for chunk in request.stream():
                output.write(chunk)
        campaign = await run_in_threadpool(
            export_service.import_campaign, conn, settings, upload
        )
    finally:
        upload.unlink(missing_ok=True)
    return to_response(request, campaign)
