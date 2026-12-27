"""Blueprints: the presets shipped with the app, checking a file, and making a campaign."""

from __future__ import annotations

import sqlite3
from functools import lru_cache
from typing import Any

from app.config import RESOURCE_ROOT, Settings
from app.errors import (
    Conflict,
    InvalidBlueprint,
    InvalidCharacter,
    MatureNotConfirmed,
    NotFound,
    PayloadTooLarge,
)
from app.schemas.blueprint import (
    MAX_BYTES,
    Blueprint,
    BlueprintApply,
    BlueprintMap,
    BlueprintReview,
    CastMember,
    PresetOut,
)
from app.schemas.character import PartyMemberCreate
from app.schemas.common import MATURE_RATINGS
from app.services import (
    bible_service,
    blueprint_check,
    campaign_service,
    notebook_service,
    quest_service,
    relationship_service,
    state_service,
    world_authored,
    world_service,
)
from app.services.names import name_key

PRESETS_DIR = RESOURCE_ROOT / "app" / "data" / "campaigns"
# Errors listed in one message.
MAX_ERRORS_SHOWN = 10


# --- Presets -----------------------------------------------------------------


@lru_cache(maxsize=1)
def _presets() -> dict[str, Blueprint]:
    """The shipped blueprints by the names of their files, which never change."""
    return {
        path.stem: Blueprint.model_validate_json(path.read_text(encoding="utf-8"))
        for path in sorted(PRESETS_DIR.glob("*.json"))
    }


def list_presets() -> list[PresetOut]:
    return [
        PresetOut(
            id=preset_id,
            content_rating=preset.content_rating,
            **preset.metadata.model_dump(),
        )
        for preset_id, preset in _presets().items()
    ]


def get_preset(preset_id: str) -> Blueprint:
    # Only looked up among the files found, so an id never becomes a path.
    preset = _presets().get(preset_id)
    if preset is None:
        raise NotFound("Preset not found")
    return preset


# --- Checking ----------------------------------------------------------------


def review(blueprint: Blueprint) -> BlueprintReview:
    if len(blueprint.to_json().encode()) > MAX_BYTES:
        raise PayloadTooLarge(f"A campaign file can be at most {MAX_BYTES // 1024} KB")
    errors, warnings = blueprint_check.review(blueprint)
    return BlueprintReview(blueprint=blueprint, errors=errors, warnings=warnings)


def _require_sound(blueprint: Blueprint) -> None:
    if errors := review(blueprint).errors:
        shown = [f"{issue.path}: {issue.message}" for issue in errors[:MAX_ERRORS_SHOWN]]
        raise InvalidBlueprint("; ".join(shown))


def preview_map(blueprint: Blueprint) -> BlueprintMap:
    """The world that apply() would make. Nothing is stored."""
    _require_sound(blueprint)
    if not blueprint.start.world:
        raise Conflict("This campaign has no world map")
    return world_service.preview_blueprint(blueprint)


def _check_party(blueprint: Blueprint, characters: list[PartyMemberCreate]) -> None:
    limit = blueprint.players.classes
    cast = {name_key(npc.name) for npc in blueprint.npcs}
    for character in characters:
        listed = character.class_name in limit.names
        if (limit.mode == "allow" and not listed) or (limit.mode == "forbid" and listed):
            raise InvalidCharacter(
                f"{character.name}: the class {character.class_name} is not allowed here"
            )
        # They would share one set of feelings.
        if name_key(character.name) in cast:
            raise Conflict(f"{character.name} is already the name of an NPC in this campaign")


# --- Making a campaign -------------------------------------------------------


def _introduce(db: sqlite3.Connection, npc: CastMember) -> None:
    """Add someone the party knows from the start, without their secrets."""
    note = ". ".join(filter(None, [npc.role.rstrip("."), npc.public]))
    state_service.create_npc(db, name=npc.name, note=note)
    if npc.disposition != "neutral":
        relationship_service.start(db, npc.name, npc.disposition)


def _unpack(db: sqlite3.Connection, blueprint: Blueprint) -> None:
    """Hand the parts to the services that own them. The player can see people and quests,
    so whatever is hidden only goes to the bible and the secret notebook."""
    bible_service.write(db, blueprint)
    for npc in blueprint.npcs:
        if npc.known:
            _introduce(db, npc)
    for quest in blueprint.story.side_quests:
        if quest.known:
            quest_service.create(db, title=quest.title, note=quest.hook)
    notebook = notebook_service.from_story(blueprint.story)
    if notebook.main or notebook.side_plots or notebook.threats:
        notebook_service.write(db, notebook)
    # The world is there already, and the story begins with what people say in its first place.
    world_authored.arrive(db)


def apply(conn: sqlite3.Connection, settings: Settings, body: BlueprintApply) -> dict[str, Any]:
    """Make a new campaign from a blueprint and a party, or nothing at all."""
    blueprint = body.blueprint
    _require_sound(blueprint)
    if blueprint.content_rating in MATURE_RATINGS and not body.confirm_mature:
        raise MatureNotConfirmed("Confirm that you are 18 or older and want mature content")
    _check_party(blueprint, body.characters)
    return campaign_service.create(
        conn,
        settings,
        display_name=blueprint.metadata.title,
        description=blueprint.premise,
        system_tag=blueprint.system_tag,
        content_rating=blueprint.content_rating,
        world=blueprint.start.world,
        start_terrain=blueprint.start.terrain,
        seed=blueprint.start.seed,
        characters=[character.model_dump() for character in body.characters],
        blueprint=blueprint,
        prepare=lambda db: _unpack(db, blueprint),
    )
