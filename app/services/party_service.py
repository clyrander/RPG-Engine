"""What a turn does to the party: dice checks, hit points, spell slots and XP.

The Dungeon Master names what happens and Python does the math. Names without a sheet,
such as monsters, are left to the Dungeon Master.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Sequence

from app.schemas.character import MAX_HP, MAX_XP, Character
from app.schemas.llm import DiceCheck, LlmMessage
from app.schemas.state import HpChange, SlotUse, StateChanges
from app.services import character_service
from app.services import rules_engine as rules
from app.services.names import name_key

# Longer lists of rolls would fill the screen.
MAX_ROLLS_SHOWN = 10


# --- Dice checks -------------------------------------------------------------


def _label(check: DiceCheck) -> str:
    if check.type == "skill":
        return check.skill
    if check.type in ("ability", "save"):
        name = rules.SRD["abilities"][check.ability]
        return f"{name} save" if check.type == "save" else name
    return check.type.replace("_", " ")


def _modifier(character: Character, check: DiceCheck) -> int | None:
    """None if the character cannot make this check. Weapons count as proficient."""
    sheet = character_service.to_out(character)
    if check.type == "skill":
        return sheet.skills[check.skill]
    if check.type == "save":
        return sheet.saves[check.ability]
    if check.type == "ability":
        return sheet.ability_modifiers[check.ability]
    if check.type == "spell_attack":
        return sheet.spell_attack
    modifiers = sheet.ability_modifiers
    best = modifiers[check.ability] if check.ability else max(modifiers["STR"], modifiers["DEX"])
    return best + sheet.proficiency_bonus


def _describe(name: str, check: DiceCheck, rolls: Sequence[int], modifier: int) -> str:
    is_attack = check.type in ("attack", "spell_attack")
    result = rules.resolve_check(rolls, modifier, check.dc, mode=check.mode, is_attack=is_attack)
    good, bad = ("hit", "miss") if is_attack else ("success", "failure")
    outcome = "critical hit" if result.critical else good if result.success else bad
    # The story was written before the result was calculated.
    if check.success is not None and check.success != result.success:
        outcome += f" (told as a {good if check.success else bad})"
    mode = "" if check.mode == "normal" else f" with {check.mode} ({', '.join(map(str, rolls))})"
    return (
        f"{name}, {_label(check)}{mode}: {result.natural} {'-' if modifier < 0 else '+'} "
        f"{abs(modifier)} = {result.total} vs {'AC' if is_attack else 'DC'} {check.dc}, {outcome}"
    )


def resolve_checks(
    messages: Iterable[LlmMessage], characters: Iterable[Character], dice: Iterable[int]
) -> list[LlmMessage]:
    """Replace the text of the party's checks with results calculated from their sheets.

    Every check takes its rolls from the dice in order, as the Dungeon Master was told to.
    """
    party = {name_key(character.name): character for character in characters}
    pool = iter(dice)
    resolved = []
    for message in messages:
        if message.type == "dice_check":
            check = message.check
            count = rules.rolls_needed(check.mode) if check else 1
            rolls = [next(pool, None) or rules.roll_dice("1d20").total for _ in range(count)]
            character = party.get(name_key(check.character)) if check else None
            modifier = _modifier(character, check) if character else None
            if modifier is not None:
                text = _describe(character.name, check, rolls, modifier)
                message = LlmMessage(type="dice_check", text=text)
            elif check and not message.text:
                text = f"{check.character}, {_label(check)} vs {check.dc}"
                message = LlmMessage(type="dice_check", text=text)
        resolved.append(message)
    return resolved


# --- State changes -----------------------------------------------------------


def _change_hp(character: Character, change: HpChange) -> tuple[Character, str]:
    amount, rolled = change.amount, ""
    if isinstance(amount, str):
        roll = rules.roll_dice(amount)
        shown = f": {', '.join(map(str, roll.rolls))}" if len(roll.rolls) <= MAX_ROLLS_SHOWN else ""
        rolled = f" ({amount}{shown})"
        amount = max(0, roll.total)
    name, hp_max = character.name, character.hp_max
    hp, temp_hp = character.hp_current, character.temp_hp
    if change.type == "temp_hp":
        # Temporary hit points do not add up; the higher number counts.
        temp_hp = min(max(temp_hp, amount), MAX_HP)
        note = f"{name} has {temp_hp} temporary HP{rolled}"
    elif change.type == "healing":
        hp = min(hp + amount, hp_max)
        note = f"{name} regains {hp - character.hp_current} HP{rolled}: {hp}/{hp_max} HP"
    else:
        absorbed = min(temp_hp, amount)
        temp_hp -= absorbed
        hp = max(0, hp - (amount - absorbed))
        note = f"{name} takes {amount} damage{rolled}: {hp}/{hp_max} HP"
    return character.model_copy(update={"hp_current": hp, "temp_hp": temp_hp}), note


def _use_slot(character: Character, use: SlotUse) -> tuple[Character, str | None]:
    slots, level = rules.spell_slots(character.class_name, character.level), use.level
    if level == 0:
        return character, None
    if rules.CLASSES[character.class_name].get("spellcasting", {}).get("slots") == "pact":
        pact_level = next(iter(slots))
        # Mystic Arcanum casts higher spells without a slot.
        if level > pact_level:
            return character, None
        level = pact_level
    used = character.spell_slots_used.get(level, 0)
    if used >= slots.get(level, 0):
        return character, f"{character.name} has no level {level} spell slot left"
    counts = {**character.spell_slots_used, level: used + 1}
    return character.model_copy(update={"spell_slots_used": counts}), None


def _award_xp(character: Character, award: int) -> tuple[Character, int]:
    gained = min(award, rules.max_xp_award(character.level), MAX_XP - character.xp)
    return character.model_copy(update={"xp": character.xp + gained}), gained


def apply_changes(conn: sqlite3.Connection, changes: StateChanges) -> list[str]:
    """Update the sheets and return lines telling the player what happened."""
    before = {name_key(item.name): item for item in character_service.read_all(conn)}
    party, notes = dict(before), []
    steps = [(change, _change_hp) for change in changes.hp_changes]
    steps += [(use, _use_slot) for use in changes.spell_slots_used]
    for change, step in steps:
        key = name_key(change.character)
        if key in party:
            party[key], note = step(party[key], change)
            if note:
                notes.append(note)

    if changes.xp_award:
        gains = []
        for key, character in party.items():
            if character.role != "npc":
                party[key], gained = _award_xp(character, changes.xp_award)
                gains.append(f"{character.name} +{gained}")
        if gains:
            notes.append(f"XP: {', '.join(gains)}")

    for key, character in party.items():
        if character != before[key]:
            character_service.save(conn, character)
    return notes
