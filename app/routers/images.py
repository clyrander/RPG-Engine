from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse

from app.dependencies import AvailableSlug, GlobalConn, SettingsDep, require_session
from app.schemas.gallery import DeletedOut, GalleryImage, ImageFilter, ImageType
from app.schemas.scene_image import SceneFilename
from app.services import gallery_service

router = APIRouter(
    prefix="/api/images", tags=["images"], dependencies=[Depends(require_session)]
)

ONE = "/{slug}/{kind}/{filename}"


@router.get("")
def list_images(
    request: Request, conn: GlobalConn, settings: SettingsDep, show: ImageFilter = "all"
) -> list[GalleryImage]:
    unavailable = request.app.state.unavailable_campaigns
    return gallery_service.list_images(conn, settings, unavailable=unavailable, show=show)


@router.delete("/unused")
def delete_unused(request: Request, conn: GlobalConn, settings: SettingsDep) -> DeletedOut:
    unavailable = request.app.state.unavailable_campaigns
    deleted = gallery_service.delete_unused(conn, settings, unavailable=unavailable)
    return DeletedOut(deleted=deleted)


@router.get(ONE)
def get_image(
    slug: AvailableSlug, kind: ImageType, filename: SceneFilename, settings: SettingsDep
) -> FileResponse:
    path = gallery_service.find_file(settings, slug, kind, filename)
    # A new picture gets a new name, but a deleted one should not stay cached for long.
    return FileResponse(path, headers={"Cache-Control": "private, max-age=3600"})


@router.delete(ONE, status_code=204)
def delete_image(
    slug: AvailableSlug,
    kind: ImageType,
    filename: SceneFilename,
    conn: GlobalConn,
    settings: SettingsDep,
    detach: bool = False,
) -> None:
    gallery_service.delete(conn, settings, slug, kind, filename, detach=detach)


@router.put(ONE + "/lock", status_code=204)
def lock_image(
    slug: AvailableSlug,
    kind: ImageType,
    filename: SceneFilename,
    conn: GlobalConn,
    settings: SettingsDep,
) -> None:
    gallery_service.lock(conn, settings, slug, kind, filename)


@router.delete(ONE + "/lock", status_code=204)
def unlock_image(
    slug: AvailableSlug,
    kind: ImageType,
    filename: SceneFilename,
    conn: GlobalConn,
    settings: SettingsDep,
    discard: bool = False,
) -> None:
    gallery_service.unlock(conn, settings, slug, kind, filename, discard=discard)


@router.post(ONE + "/restore", status_code=204)
def restore_image(
    slug: AvailableSlug,
    kind: ImageType,
    filename: SceneFilename,
    conn: GlobalConn,
    settings: SettingsDep,
) -> None:
    gallery_service.restore(conn, settings, slug, kind, filename)
