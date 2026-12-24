from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from app.dependencies import require_session
from app.services import rules_engine

router = APIRouter(
    prefix="/api/rules", tags=["rules"], dependencies=[Depends(require_session)]
)


@router.get("/dnd5e")
def get_rules() -> dict[str, Any]:
    """The SRD tables: classes, skills, feats and spells to choose from."""
    return rules_engine.SRD
