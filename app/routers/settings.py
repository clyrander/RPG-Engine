from __future__ import annotations

from fastapi import APIRouter, Depends

from app.dependencies import GlobalConn, require_session
from app.schemas.settings import (
    ImageServer,
    ModelList,
    Provider,
    SettingsOut,
    SettingsUpdate,
)
from app.services import image_service, llm_service, settings_service

router = APIRouter(
    prefix="/api/settings", tags=["settings"], dependencies=[Depends(require_session)]
)


@router.get("")
def get_settings(conn: GlobalConn) -> SettingsOut:
    return settings_service.read(conn)


@router.patch("")
def update_settings(body: SettingsUpdate, conn: GlobalConn) -> SettingsOut:
    return settings_service.update(conn, body.model_dump(exclude_unset=True))


@router.post("/test-llm", status_code=204)
def test_llm(conn: GlobalConn) -> None:
    """Ask the saved Dungeon Master model for a short answer, which may cost a little."""
    connection, model = settings_service.get_dungeon_master(conn)
    llm_service.check(connection, model)


@router.get("/models")
def list_models(provider: Provider, conn: GlobalConn) -> ModelList:
    connection = settings_service.get_connection(conn, provider)
    return ModelList(models=llm_service.list_models(connection))


@router.get("/image-models")
def list_image_models(provider: ImageServer, conn: GlobalConn) -> ModelList:
    connection = settings_service.get_image_connection(conn, provider)
    return ModelList(models=image_service.list_models(connection))
