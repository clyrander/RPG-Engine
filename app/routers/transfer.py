from __future__ import annotations

import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from app.dependencies import AvailableSlug, GlobalConn, SettingsDep, require_session
from app.routers.campaigns import to_response
from app.schemas.campaigns import ImportOut
from app.services import export_service

router = APIRouter(
    prefix="/api/campaigns", tags=["transfer"], dependencies=[Depends(require_session)]
)


@router.get("/{slug}/export")
def export_campaign(
    slug: AvailableSlug, conn: GlobalConn, settings: SettingsDep
) -> FileResponse:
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
) -> ImportOut:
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
        campaign, was_mature = await run_in_threadpool(
            export_service.import_campaign, conn, settings, upload
        )
    finally:
        upload.unlink(missing_ok=True)
    imported = to_response(request, campaign)
    return ImportOut(**imported.model_dump(), mature_turned_off=was_mature)
