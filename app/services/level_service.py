"""Level a character up, by XP or as a milestone.

apply() must run inside the caller's transaction().
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable

from app.errors import Conflict, InvalidCharacter
from app.schemas.character import Character, CharacterOut, LevelUpOut, LevelUpRequest
from app.services import character_service
from app.services import rules_engine as rules
from app.services.names import name_key

ABILITY_SCORE_IMPROVEMENT = "Ability Score Improvement"
# For feats outside the SRD, whose rules we do not know.
MAX_CUSTOM_INCREASE = 2


def _needs_subclass(character: Character, to_level: int) -> bool:
    """Also true later on, for characters created without a subclass."""
    first = rules.CLASSES[character.class_name]["subclass_levels"][0]
    return character.subclass is None and to_level >= first


def _needs_feat(character: Character, to_level: int) -> bool:
    return to_level in rules.CLASSES[character.class_name]["feat_levels"]


def _available_feats(
    character: Character, to_level: int, features: list[str]
) -> dict[str, rules.FeatOption]:
    taken = {choice.feat for choice in character.level_choices} | set(features)
    return rules.available_feats(character.abilities, to_level, features, taken)


def options(conn: sqlite3.Connection, character_id: int) -> LevelUpOut:
    character = character_service.get(conn, character_id)
    if character.level >= rules.MAX_LEVEL:
        raise Conflict("This character is already at the highest level")
    to_level, class_name = character.level + 1, character.class_name
    entry = rules.CLASSES[class_name]
    subclass_features = entry["subclasses"].get(character.subclass, {})
    constitution = character.abilities["CON"]
    needs_feat = _needs_feat(character, to_level)
    features = character_service.swapped_features(character, to_level, character.subclass)
    cantrips, spells = rules.spells_gained(class_name, to_level)
    return LevelUpOut(
        to_level=to_level,
        has_enough_xp=rules.level_for_xp(character.xp) >= to_level,
        hit_points=rules.max_hit_points(class_name, to_level, constitution)
        - rules.max_hit_points(class_name, character.level, constitution),
        features=[
            *entry["features"].get(str(to_level), []),
            *subclass_features.get(str(to_level), []),
        ],
        needs_subclass=_needs_subclass(character, to_level),
        needs_feat=needs_feat,
        feats=_available_feats(character, to_level, features) if needs_feat else {},
        new_cantrips=cantrips,
        new_spells=spells,
        highest_spell_level=rules.highest_spell_level(class_name, to_level),
    )


# --- Applying the choices ----------------------------------------------------


def _srd_name(name: str, known: Iterable[str]) -> str:
    """The SRD's spelling of a name, or the name itself if it is the player's own."""
    key = name_key(name)
    return next((item for item in known if name_key(item) == key), name)


def _check_choices(character: Character, choices: LevelUpRequest) -> None:
    for needed, given, label in (
        (_needs_subclass(character, choices.to_level), choices.subclass, "subclass"),
        (_needs_feat(character, choices.to_level), choices.feat, "feat"),
    ):
        if needed and given is None:
            raise InvalidCharacter(f"Choose a {label} for this level")
        if given is not None and not needed:
            raise InvalidCharacter(f"This level does not give a new {label}")
    if choices.increases and choices.feat is None:
        raise InvalidCharacter("Only a feat can raise ability scores")


def _raised_abilities(
    character: Character, choices: LevelUpRequest, feat: str, features: list[str]
) -> dict[str, int]:
    """The ability scores after a feat, if the character may take it."""
    total = sum(choices.increases.values())
    if feat in rules.SRD["feats"]:
        option = _available_feats(character, choices.to_level, features).get(feat)
        if option is None:
            raise InvalidCharacter(f"This character cannot take {feat}")
        if total != option.increase:
            raise InvalidCharacter(f"{feat} raises ability scores by {option.increase} in total")
    else:
        max_score = 30 if choices.to_level >= 19 else 20
        option = rules.FeatOption(rules.ABILITIES, MAX_CUSTOM_INCREASE, max_score)
        if total > option.increase:
            raise InvalidCharacter(f"A feat can raise ability scores by {option.increase} at most")

    abilities = dict(character.abilities)
    for ability, points in choices.increases.items():
        abilities[ability] += points
        if ability not in option.abilities or abilities[ability] > option.max_score:
            raise InvalidCharacter(f"{feat} cannot raise {ability} by {points}")
    return abilities


def _used_slots(character: Character, to_level: int) -> dict[int, int]:
    """Pact slots all move to a new spell level, so the used ones have to follow."""
    casting = rules.CLASSES[character.class_name].get("spellcasting")
    if casting is None or casting["slots"] != "pact":
        return character.spell_slots_used
    ((slot, count),) = rules.spell_slots(character.class_name, to_level).items()
    return {slot: min(sum(character.spell_slots_used.values()), count)}


def apply(conn: sqlite3.Connection, character_id: int, choices: LevelUpRequest) -> CharacterOut:
    character = character_service.get(conn, character_id)
    to_level = choices.to_level
    if to_level != character.level + 1:
        raise Conflict(f"This character is at level {character.level} now")
    _check_choices(character, choices)

    values = character.model_dump()
    if choices.subclass is not None:
        known = rules.CLASSES[character.class_name]["subclasses"]
        values["subclass"] = _srd_name(choices.subclass, known)
    features = character_service.swapped_features(character, to_level, values["subclass"])
    if choices.feat is not None:
        feat = _srd_name(choices.feat, rules.SRD["feats"])
        values["abilities"] = _raised_abilities(character, choices, feat, features)
        values["level_choices"].append(
            {"level": to_level, "feat": feat, "increases": choices.increases}
        )
        # An improvement already shows in the scores.
        if feat != ABILITY_SCORE_IMPROVEMENT and feat not in features:
            features.append(feat)

    known_spells = {name_key(spell.name) for spell in character.spells}
    for spell in choices.spells:
        if name_key(spell.name) in known_spells:
            raise InvalidCharacter("The character already has one of these spells")
        known_spells.add(name_key(spell.name))
        values["spells"].append(spell.model_dump())

    values |= {
        "level": to_level,
        # After a milestone, XP continues from the new level.
        "xp": max(character.xp, rules.xp_for_level(to_level)),
        "hit_dice_remaining": character.hit_dice_remaining + 1,
        "unlocked_features": features,
        "spell_slots_used": _used_slots(character, to_level),
        **character_service.shifted_hit_points(character, to_level, values["abilities"]["CON"]),
    }
    return character_service.save(conn, character_service.checked(values))
