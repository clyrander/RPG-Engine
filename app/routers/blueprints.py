from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from app.dependencies import GlobalConn, SettingsDep, require_session
from app.routers.campaigns import to_response
from app.schemas.blueprint import (
    Blueprint,
    BlueprintApply,
    BlueprintMap,
    BlueprintReview,
    DraftOut,
    DraftRequest,
    PresetOut,
)
from app.schemas.campaigns import CampaignOut
from app.services import blueprint_service, draft_service

router = APIRouter(
    prefix="/api/blueprints", tags=["blueprints"], dependencies=[Depends(require_session)]
)


@router.get("")
def list_presets() -> list[PresetOut]:
    """The campaigns shipped with the app, without what is in them."""
    return blueprint_service.list_presets()


@router.get("/{preset_id}")
def get_preset(preset_id: str) -> Blueprint:
    """A whole preset, secrets included, as it is meant to be edited."""
    return blueprint_service.get_preset(preset_id)


@router.post("/validate")
def validate_blueprint(body: Blueprint) -> BlueprintReview:
    """Check a file and fill in its defaults. Nothing is stored."""
    return blueprint_service.review(body)


@router.post("/map")
def preview_map(body: Blueprint) -> BlueprintMap:
    """The world that a blueprint would get. Without a seed, one that fits it is chosen."""
    return blueprint_service.preview_map(body)


@router.post("/generate")
def generate_sections(body: DraftRequest, conn: GlobalConn) -> DraftOut:
    """Let the LLM write parts of a blueprint, and wait for it. Nothing is stored."""
    return draft_service.generate(conn, body)


@router.post("/apply", status_code=201)
def apply_blueprint(
    body: BlueprintApply, request: Request, conn: GlobalConn, settings: SettingsDep
) -> CampaignOut:
    return to_response(request, blueprint_service.apply(conn, settings, body))
