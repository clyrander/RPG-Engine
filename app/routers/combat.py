from __future__ import annotations

from fastapi import APIRouter, Depends

from app.dependencies import AvailableSlug, GlobalConn, RowId, SettingsDep, require_session
from app.schemas.combat import CombatOut, EnemyHpChange
from app.services import campaign_service, combat_service

router = APIRouter(
    prefix="/api/campaigns/{slug}/combat",
    tags=["combat"],
    dependencies=[Depends(require_session)],
)


@router.post("/next")
def next_turn(slug: AvailableSlug, conn: GlobalConn, settings: SettingsDep) -> CombatOut:
    """Move on to the next combatant who can act."""
    with campaign_service.editing(conn, settings, slug) as db:
        return combat_service.next_turn(db)


@router.post("/end", status_code=204)
def end_fight(slug: AvailableSlug, conn: GlobalConn, settings: SettingsDep) -> None:
    with campaign_service.editing(conn, settings, slug) as db:
        combat_service.end_fight(db)


@router.post("/enemies/{combatant_id}/hp")
def change_enemy_hp(
    slug: AvailableSlug,
    combatant_id: RowId,
    body: EnemyHpChange,
    conn: GlobalConn,
    settings: SettingsDep,
) -> CombatOut:
    """Correct an enemy's hit points without showing them."""
    with campaign_service.editing(conn, settings, slug) as db:
        return combat_service.change_enemy_hp(db, combatant_id, body.delta)
