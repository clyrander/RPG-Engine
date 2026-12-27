"""Character sheets in a campaign's database.

Functions that write must run inside the caller's transaction().
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from typing import Any

from pydantic import ValidationError

from app.errors import Conflict, InvalidCharacter, NotFound
from app.schemas.character import MAX_HP, Character, CharacterOut, SlotsOut
from app.services import relationship_service
from app.services import rules_engine as rules
from app.services.names import name_key

COLUMNS = tuple(Character.model_fields)
JSON_COLUMNS = frozenset(
    {
        "abilities",
        "skill_proficiencies",
        "expertise",
        "save_proficiencies",
        "unlocked_features",
        "spells",
        "spell_slots_used",
        "level_choices",
        "features_used",
    }
)


def _from_row(row: sqlite3.Row) -> Character:
    return Character(
        **{
            column: json.loads(row[column]) if column in JSON_COLUMNS else row[column]
            for column in COLUMNS
        }
    )


def _to_row(character: Character) -> dict[str, object]:
    values = character.model_dump(mode="json")
    for column in JSON_COLUMNS:
        values[column] = json.dumps(values[column], ensure_ascii=False)
    return {**values, "name_key": name_key(character.name)}


def read_all(conn: sqlite3.Connection) -> list[Character]:
    return [_from_row(row) for row in conn.execute("SELECT * FROM characters ORDER BY id")]


def _insert(conn: sqlite3.Connection, row: dict[str, object]) -> int:
    cursor = conn.execute(
        f"""
        INSERT INTO characters ({", ".join(row)})
        VALUES ({", ".join(f":{column}" for column in row)})
        """,
        row,
    )
    return cursor.lastrowid


def replace_all(conn: sqlite3.Connection, characters: Iterable[Character]) -> None:
    """Make these the only characters, keeping their ids."""
    conn.execute("DELETE FROM characters")
    for character in characters:
        _insert(conn, _to_row(character))


def check_all(conn: sqlite3.Connection) -> None:
    """Raise ValueError if an imported database holds an invalid character."""
    for row in conn.execute("SELECT * FROM characters"):
        try:
            character = _from_row(row)
        except RecursionError as exc:
            raise ValueError("A character is nested too deeply") from exc
        # A wrong key would allow two characters with the same name.
        if row["name_key"] != name_key(character.name):
            raise ValueError("A character has the wrong name key")


# --- Showing them to the player ----------------------------------------------


def condition(character: Character) -> rules.Condition:
    if character.role == "npc" and character.hp_current == 0:
        return "down"
    return rules.condition(
        character.hp_current, character.death_save_successes, character.death_save_failures
    )


def feature_uses(character: Character) -> dict[str, rules.FeatureUses]:
    return rules.feature_uses(
        character.class_name, character.level, character.abilities, character.unlocked_features
    )


def to_out(character: Character) -> CharacterOut:
    """Add everything that follows from the sheet, so it is never stored twice."""
    abilities, level, class_name = character.abilities, character.level, character.class_name
    used = character.spell_slots_used
    return CharacterOut(
        **character.model_dump(),
        condition=condition(character),
        bloodied=rules.is_bloodied(character.hp_current, character.hp_max),
        species_traits=rules.species_traits(character.species),
        proficiency_bonus=rules.proficiency_bonus(level),
        ability_modifiers={
            ability: rules.ability_modifier(abilities[ability]) for ability in rules.ABILITIES
        },
        skills={
            skill: rules.skill_modifier(
                skill,
                abilities,
                level,
                proficient=skill in character.skill_proficiencies,
                expertise=skill in character.expertise,
            )
            for skill in rules.SKILLS
        },
        saves={
            ability: rules.save_modifier(
                ability, abilities, level, proficient=ability in character.save_proficiencies
            )
            for ability in rules.ABILITIES
        },
        spell_slots={
            slot: SlotsOut(current=max(0, count - used.get(slot, 0)), max=count)
            for slot, count in rules.spell_slots(class_name, level).items()
        },
        feature_uses={
            name: SlotsOut(
                current=max(0, uses.max - character.features_used.get(name, 0)), max=uses.max
            )
            for name, uses in feature_uses(character).items()
        },
        spell_attack=rules.spell_attack_modifier(class_name, abilities, level),
        spell_save_dc=rules.spell_save_dc(class_name, abilities, level),
        next_level_xp=rules.xp_for_level(level + 1) if level < rules.MAX_LEVEL else None,
        can_level_up=rules.level_for_xp(character.xp) > level,
    )


# --- Edits by the player -----------------------------------------------------


def checked(values: dict[str, Any]) -> Character:
    """Validate a whole sheet, as fields that are fine alone may not fit together."""
    try:
        return Character.model_validate(values)
    except ValidationError as exc:
        message = exc.errors()[0]["msg"].removeprefix("Value error, ")
        raise InvalidCharacter(message) from exc


def get(conn: sqlite3.Connection, character_id: int) -> Character:
    row = conn.execute("SELECT * FROM characters WHERE id = ?", (character_id,)).fetchone()
    if row is None:
        raise NotFound("Character not found")
    return _from_row(row)


def save(conn: sqlite3.Connection, character: Character) -> CharacterOut:
    """Store a changed sheet and return it as it is shown."""
    row = _to_row(character)
    try:
        conn.execute(
            f"UPDATE characters SET {', '.join(f'{c} = :{c}' for c in row)} WHERE id = :id", row
        )
    except sqlite3.IntegrityError as exc:
        raise Conflict("There is already a character with this name") from exc
    return to_out(character)


def create(conn: sqlite3.Connection, choices: dict[str, Any]) -> CharacterOut:
    """Build a sheet at full health from the player's choices."""
    class_name, level = choices["class_name"], choices["level"]
    hit_points = rules.max_hit_points(class_name, level, choices["abilities"]["CON"])
    armor_class = choices["ac"]
    if armor_class is None:
        armor_class = rules.unarmored_armor_class(class_name, choices["abilities"])
    character = checked(
        {
            **choices,
            "ac": armor_class,
            "id": 0,
            "xp": rules.xp_for_level(level),
            "hp_current": hit_points,
            "hp_max": hit_points,
            "hit_dice_remaining": level,
            "save_proficiencies": rules.CLASSES[class_name]["saving_throws"],
            "unlocked_features": rules.class_features(class_name, level, choices["subclass"]),
        }
    )
    try:
        # Without an id, SQLite picks the next one.
        character_id = _insert(conn, _to_row(character) | {"id": None})
    except sqlite3.IntegrityError as exc:
        raise Conflict("There is already a character with this name") from exc
    if character.role == "companion" and character.starting_disposition != "neutral":
        relationship_service.start(conn, character.name, character.starting_disposition)
    return to_out(get(conn, character_id))


def shifted_hit_points(old: Character, level: int, constitution: int) -> dict[str, int]:
    """Hit points at a new level or Constitution, keeping manual adjustments."""
    change = rules.max_hit_points(old.class_name, level, constitution) - rules.max_hit_points(
        old.class_name, old.level, old.abilities["CON"]
    )
    hp_max = max(1, min(old.hp_max + change, MAX_HP))
    # Someone at 0 hit points stays down.
    gained = change if change > 0 and old.hp_current > 0 else 0
    return {"hp_max": hp_max, "hp_current": min(old.hp_current + gained, hp_max)}


def swapped_features(old: Character, level: int, subclass: str | None) -> list[str]:
    """Features at a new level or subclass, leaving the player's own changes alone."""
    before = rules.class_features(old.class_name, old.level, old.subclass)
    after = rules.class_features(old.class_name, level, subclass)
    kept = [f for f in old.unlocked_features if f in after or f not in before]
    return kept + [f for f in after if f not in before and f not in kept]


def update(
    conn: sqlite3.Connection, character_id: int, changes: dict[str, Any]
) -> CharacterOut:
    old = get(conn, character_id)
    values = old.model_dump()
    if "abilities" in changes and "hp_max" not in changes:
        values |= shifted_hit_points(old, old.level, changes["abilities"]["CON"])
    if "subclass" in changes:
        values["unlocked_features"] = swapped_features(old, old.level, changes["subclass"])
    values |= changes
    if "hp_current" not in changes:
        values["hp_current"] = min(values["hp_current"], values["hp_max"])
    if values["hp_current"] > 0 or values["role"] == "npc":
        # Saves sent along are left in, so checked() can explain why they do not fit.
        for field in ("death_save_successes", "death_save_failures"):
            values[field] = changes.get(field, 0)
    if "spell_slots_used" in changes:
        slots = rules.spell_slots(old.class_name, old.level)
        if any(count > slots.get(slot, 0) for slot, count in changes["spell_slots_used"].items()):
            raise InvalidCharacter("The character does not have that many spell slots")

    character = checked(values)
    if "features_used" in changes:
        known = feature_uses(character)
        for name, count in character.features_used.items():
            if name not in known or count > known[name].max:
                raise InvalidCharacter(f"The character does not have that many uses of {name}")
    changed = save(conn, character)
    if changed.name != old.name:
        relationship_service.rename(conn, old.name, changed.name)
    disposition = changed.starting_disposition
    is_new = old.role != "companion" and disposition != "neutral"
    if changed.role == "companion" and (is_new or disposition != old.starting_disposition):
        relationship_service.start(conn, changed.name, disposition)
    return changed


def delete(conn: sqlite3.Connection, character_id: int) -> Character:
    """Delete a character and return it, as its portrait has to be removed too."""
    character = get(conn, character_id)
    conn.execute("DELETE FROM characters WHERE id = ?", (character_id,))
    return character
