"""What a Short or Long Rest gives back, by the rules of the SRD 5.2.1.

The Hit Dice are rolled by plan() and stored on the turn, so that a rest cannot be
repeated for better rolls. apply() must run inside the caller's transaction().
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Mapping, Sequence

from app.errors import Conflict
from app.schemas.character import Character
from app.schemas.dice import Rolled
from app.schemas.rest import Rest, RestKind
from app.services import character_service
from app.services import rules_engine as rules

# Once per Long Rest, these give back spell slots at the end of a Short Rest.
SLOT_RECOVERY = ("Arcane Recovery", "Natural Recovery")
MAX_RECOVERED_SLOT = 5
# The same for Sorcery Points, which are the uses of Font of Magic.
POINT_RECOVERY = "Sorcerous Restoration"
SORCERY_POINTS = "Font of Magic"
HOURS: dict[RestKind, int] = {"short_rest": 1, "long_rest": 8}
DEFAULT_TEXTS: dict[RestKind, str] = {
    "short_rest": "We take a short rest.",
    "long_rest": "We take a long rest.",
}


def _has_pact_slots(character: Character) -> bool:
    casting = rules.CLASSES[character.class_name].get("spellcasting")
    return casting is not None and casting["slots"] == "pact"


def _recover_slots(used: dict[int, int], budget: int) -> dict[int, int]:
    """Give back slots worth this many levels together, the highest first."""
    left = dict(used)
    for level in range(min(budget, MAX_RECOVERED_SLOT), 0, -1):
        while level <= budget and left.get(level, 0) > 0:
            left[level] -= 1
            budget -= level
    return {level: count for level, count in left.items() if count}


def _use_recovery(character: Character) -> Character:
    """Use the features that restore magic on a Short Rest, if they would help."""
    slots, features = character.spell_slots_used, dict(character.features_used)
    available = {
        name
        for name, uses in character_service.feature_uses(character).items()
        if features.get(name, 0) < uses.max
    }
    for name in SLOT_RECOVERY:
        if name in available:
            recovered = _recover_slots(slots, (character.level + 1) // 2)
            if sum(recovered.values()) < sum(slots.values()):
                slots, features[name] = recovered, features.get(name, 0) + 1
    if POINT_RECOVERY in available and features.get(SORCERY_POINTS, 0) > 0:
        features[SORCERY_POINTS] = max(0, features[SORCERY_POINTS] - character.level // 2)
        features[POINT_RECOVERY] = features.get(POINT_RECOVERY, 0) + 1
    return character.model_copy(update={"spell_slots_used": slots, "features_used": features})


def short_rest(
    character: Character, rolls: Sequence[int], *, recover: bool = False
) -> tuple[Character, str]:
    """The sheet after an hour of rest, and a line telling the player about it.

    rolls are the Hit Dice the player offers. Those left at full hit points are kept.
    """
    if character.hp_current == 0:
        return character, f"{character.name} is at 0 HP and gains nothing from the rest"
    modifier = rules.ability_modifier(character.abilities["CON"])
    hp, spent = character.hp_current, []
    for roll in rolls[: character.hit_dice_remaining]:
        if hp >= character.hp_max:
            break
        hp = min(character.hp_max, hp + max(1, roll + modifier))
        spent.append(roll)
    regained = {
        name: uses.short_rest for name, uses in character_service.feature_uses(character).items()
    }
    features = {
        name: max(0, count - regained.get(name, 0))
        for name, count in character.features_used.items()
    }
    rested = character.model_copy(
        update={
            "hp_current": hp,
            "hit_dice_remaining": character.hit_dice_remaining - len(spent),
            "spell_slots_used": {} if _has_pact_slots(character) else character.spell_slots_used,
            "features_used": {name: count for name, count in features.items() if count},
        }
    )
    if recover:
        rested = _use_recovery(rested)
    note = f"{character.name} takes a Short Rest: {hp}/{character.hp_max} HP"
    if spent:
        die = rules.CLASSES[character.class_name]["hit_die"]
        note += f", {len(spent)}d{die} Hit Dice spent ({', '.join(map(str, spent))})"
        note = Rolled(note, die, spent)
    return rested, note


def long_rest(character: Character) -> tuple[Character, str]:
    """The sheet after a night's rest, and a line telling the player about it."""
    name, hp_max = character.name, character.hp_max
    if character_service.condition(character) == "dead":
        return character, f"{name} is dead and gains nothing from the rest"
    if character.hp_current == 0:
        # A rest needs 1 hit point to begin. The stable wake up during the night.
        update = {"hp_current": 1, "death_save_successes": 0, "death_save_failures": 0}
        return character.model_copy(update=update), f"{name} wakes up: 1/{hp_max} HP"
    rested = character.model_copy(
        update={
            "hp_current": hp_max,
            "temp_hp": 0,
            "hit_dice_remaining": character.level,
            "spell_slots_used": {},
            "features_used": {},
        }
    )
    return rested, f"{name} takes a Long Rest: {hp_max}/{hp_max} HP, everything restored"


# --- The whole party ---------------------------------------------------------


def _party(characters: Iterable[Character]) -> list[Character]:
    return [item for item in characters if item.role != "npc"]


def check_allowed(characters: Iterable[Character], *, in_combat: bool) -> None:
    party = _party(characters)
    if not party:
        raise Conflict("There is nobody in the party to rest")
    if in_combat:
        raise Conflict("The party cannot rest during a fight")
    if any(character_service.condition(item) == "dying" for item in party):
        raise Conflict("The party cannot rest while someone is dying")


def plan(
    kind: RestKind,
    characters: Iterable[Character],
    hit_dice: Mapping[int, int],
    *,
    recover: bool,
    narrate: bool,
) -> Rest:
    """Roll the Hit Dice the player wants to spend, as far as there are any."""
    rolls = {}
    for character in _party(characters) if kind == "short_rest" else ():
        count = min(hit_dice.get(character.id, 0), character.hit_dice_remaining)
        if count:
            die = rules.CLASSES[character.class_name]["hit_die"]
            rolls[character.id] = list(rules.roll_dice(f"{count}d{die}").rolls)
    return Rest(kind=kind, rolls=rolls, recover=recover, narrate=narrate)


def rest_party(characters: Iterable[Character], rest: Rest) -> tuple[list[Character], list[str]]:
    """The characters after the rest, and lines telling what it did. NPCs are left alone."""
    after, notes = [], []
    for character in characters:
        if character.role != "npc":
            if rest.kind == "long_rest":
                character, note = long_rest(character)
            else:
                rolls = rest.rolls.get(character.id, [])
                character, note = short_rest(character, rolls, recover=rest.recover)
            notes.append(note)
        after.append(character)
    return after, notes


def apply(conn: sqlite3.Connection, rest: Rest) -> list[str]:
    """Update the sheets and return lines telling the player what happened."""
    before = character_service.read_all(conn)
    after, notes = rest_party(before, rest)
    for old, new in zip(before, after, strict=True):
        if new != old:
            character_service.save(conn, new)
    return notes
