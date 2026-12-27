"""What a turn does to the party: dice checks, death saves, hit points, spell slots and XP.

The Dungeon Master names what happens and Python does the math. Names without a sheet,
such as monsters, are left to combat_service.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable, Iterator, Mapping, Sequence

from app.schemas.character import MAX_HP, MAX_XP, Character
from app.schemas.dice import Dice, Rolled
from app.schemas.llm import AppMessage, DiceCheck, LlmMessage
from app.schemas.state import FeatureUse, HpChange, SlotUse, StateChanges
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


def _is_attack(check: DiceCheck) -> bool:
    return check.type in ("attack", "spell_attack")


def _result(check: DiceCheck, rolls: Sequence[int], modifier: int) -> rules.CheckResult:
    return rules.resolve_check(
        rolls, modifier, check.dc, mode=check.mode, is_attack=_is_attack(check)
    )


def _is_told_wrong(check: DiceCheck, result: rules.CheckResult) -> bool:
    """The story was written before the result was calculated."""
    return check.success is not None and check.success != result.success


def _describe(name: str, check: DiceCheck, rolls: Sequence[int], modifier: int) -> str:
    is_attack, result = _is_attack(check), _result(check, rolls, modifier)
    good, bad = ("hit", "miss") if is_attack else ("success", "failure")
    outcome = "critical hit" if result.critical else good if result.success else bad
    if _is_told_wrong(check, result):
        outcome += f" (told as a {good if check.success else bad})"
    mode = "" if check.mode == "normal" else f" with {check.mode} ({', '.join(map(str, rolls))})"
    return (
        f"{name}, {_label(check)}{mode}: {result.natural} {'-' if modifier < 0 else '+'} "
        f"{abs(modifier)} = {result.total} vs {'AC' if is_attack else 'DC'} {check.dc}, {outcome}"
    )


def count_checks(
    messages: Iterable[LlmMessage], characters: Iterable[Character]
) -> tuple[int, int]:
    """How many of the party's checks are only a text, and how many there are in all.

    Call before resolve_checks(). A text counts if it starts with the name of a character or
    is spoken by one, as names later in it may be the target.
    """
    party = {name_key(character.name) for character in characters}
    names = "|".join(map(re.escape, party))
    # Not "Mira's opponent".
    starts_with_name = re.compile(rf"(?:{names})(?![\w'’])")
    unstructured = structured = 0
    for message in messages:
        if message.type != "dice_check" or not party:
            continue
        if message.check:
            structured += name_key(message.check.character) in party
        elif name_key(message.speaker) in party or starts_with_name.match(name_key(message.text)):
            unstructured += 1
    return unstructured, unstructured + structured


def _rolls_needed(message: LlmMessage) -> int:
    if message.type != "dice_check":
        return 0
    return rules.rolls_needed(message.check.mode) if message.check else 1


def with_enough_dice(messages: Iterable[LlmMessage], dice: Sequence[int]) -> list[int]:
    """The dice, with more rolled if the checks need them.

    Rolled once and then kept, so that a corrected reply gets the same rolls.
    """
    missing = sum(map(_rolls_needed, messages)) - len(dice)
    return [*dice, *(rules.roll_dice("1d20").total for _ in range(missing))]


def _with_rolls(
    messages: Sequence[LlmMessage], characters: Iterable[Character], dice: Sequence[int]
) -> Iterator[tuple[LlmMessage, list[int], Character | None, int | None]]:
    """Each message with its rolls, and with whose check it is and the modifier if the app
    can calculate it.

    Every check takes its rolls from the dice in order, as the Dungeon Master was told to.
    """
    party = {name_key(character.name): character for character in characters}
    pool = iter(with_enough_dice(messages, dice))
    for message in messages:
        rolls = [next(pool) for _ in range(_rolls_needed(message))]
        check = message.check
        character = party.get(name_key(check.character)) if check else None
        yield message, rolls, character, _modifier(character, check) if character else None


def resolve_checks(
    messages: Sequence[LlmMessage], characters: Iterable[Character], dice: Sequence[int]
) -> list[LlmMessage]:
    """Replace the text of the party's checks with results calculated from their sheets."""
    resolved = []
    for message, rolls, character, modifier in _with_rolls(messages, characters, dice):
        check = message.check
        if modifier is not None:
            text = _describe(character.name, check, rolls, modifier)
            message = AppMessage(text=text, dice=[Dice(sides=20, rolls=rolls)])
        elif check and not message.text:
            text = f"{check.character}, {_label(check)} vs {check.dc}"
            message = LlmMessage(type="dice_check", text=text)
        resolved.append(message)
    return resolved


def find_mismatches(
    messages: Sequence[LlmMessage], characters: Iterable[Character], dice: Sequence[int]
) -> list[str]:
    """The party's checks that the story tells wrong, as the player would see them."""
    return [
        _describe(character.name, message.check, rolls, modifier)
        for message, rolls, character, modifier in _with_rolls(messages, characters, dice)
        if modifier is not None
        and _is_told_wrong(message.check, _result(message.check, rolls, modifier))
    ]


def _check_key(message: LlmMessage) -> tuple[object, ...]:
    """What a check is about, apart from how it went."""
    if check := message.check:
        who = name_key(check.character)
        return who, check.type, check.skill, check.ability, check.dc, check.mode
    return (" ".join(message.text.split()),)


def has_same_checks(old: Iterable[LlmMessage], new: Iterable[LlmMessage]) -> bool:
    """Whether a corrected reply has the same checks in the same order, so that it can
    neither reroll nor avoid a result."""
    before = [message for message in old if message.type == "dice_check"]
    after = [message for message in new if message.type == "dice_check"]
    if list(map(_check_key, before)) != list(map(_check_key, after)):
        return False
    # Leaving out how a check was told would hide a mismatch.
    return not any(
        a.check and b.check and a.check.success is not None and b.check.success is None
        for a, b in zip(before, after, strict=True)
    )


# --- Death saving throws -----------------------------------------------------


def _describe_condition(character: Character) -> str:
    condition = character_service.condition(character)
    if condition != "dying":
        return condition
    return (
        f"dying ({character.death_save_successes}/{rules.DEATH_SAVES} successes, "
        f"{character.death_save_failures}/{rules.DEATH_SAVES} failures)"
    )


def assign_death_saves(
    characters: Iterable[Character], dice: Sequence[int]
) -> tuple[dict[int, int], list[int]]:
    """Give each dying character a roll, by id, and return the dice that are left.

    The rolls come from the end, so the Dungeon Master's dice keep their order. If the
    dice ever run out, the rest of the dying wait until the next turn.
    """
    dying = [item for item in characters if character_service.condition(item) == "dying"]
    rolls = {item.id: roll for item, roll in zip(dying, reversed(dice), strict=False)}
    return rolls, list(dice[: len(dice) - len(rolls)])


def make_death_saves(
    characters: Iterable[Character], rolls: Mapping[int, int]
) -> tuple[list[Character], list[str]]:
    """The characters after their saves, and lines telling what happened.

    Whoever is no longer dying makes no save, as the player may have edited the sheet
    since the rolls were assigned.
    """
    after, notes = [], []
    for character in characters:
        roll = rolls.get(character.id)
        if roll is not None and character_service.condition(character) == "dying":
            hp, successes, failures = rules.death_save(
                roll, character.death_save_successes, character.death_save_failures
            )
            character = character.model_copy(
                update={
                    "hp_current": hp,
                    "death_save_successes": successes,
                    "death_save_failures": failures,
                }
            )
            outcome = "back up with 1 HP" if hp else _describe_condition(character)
            result = "success" if roll >= 10 else "two failures" if roll == 1 else "failure"
            text = f"{character.name}, death save: {roll}, {result}, {outcome}"
            notes.append(Rolled(text, 20, [roll]))
        after.append(character)
    return after, notes


def apply_death_saves(conn: sqlite3.Connection, rolls: Mapping[int, int]) -> list[str]:
    """Update the sheets and return lines telling the player what happened."""
    before = character_service.read_all(conn)
    after, notes = make_death_saves(before, rolls)
    for old, new in zip(before, after, strict=True):
        if new != old:
            character_service.save(conn, new)
    return notes


# --- State changes -----------------------------------------------------------


def roll_amount(change: HpChange) -> tuple[int, str, rules.DiceRoll | None]:
    """The number of hit points, how to show the roll, and the roll if there was one."""
    if not isinstance(change.amount, str):
        return change.amount, "", None
    roll = rules.roll_dice(change.amount)
    shown = f": {', '.join(map(str, roll.rolls))}" if len(roll.rolls) <= MAX_ROLLS_SHOWN else ""
    return max(0, roll.total), f" ({change.amount}{shown})", roll


def with_dice(note: str, change: HpChange, roll: rules.DiceRoll | None) -> str:
    """The line with its dice, so that the page can show them roll."""
    if roll is None or len(roll.rolls) > MAX_ROLLS_SHOWN:
        return note
    return Rolled(note, rules.parse_dice(change.amount)[1], roll.rolls)


def _change_hp(character: Character, change: HpChange) -> tuple[Character, str | None]:
    if character_service.condition(character) == "dead":
        # Only the player can bring someone back, by editing the sheet.
        healed = change.type == "healing"
        return character, f"{character.name} is dead and cannot be healed" if healed else None
    amount, rolled, roll = roll_amount(change)
    name, hp_max = character.name, character.hp_max
    hp, temp_hp = character.hp_current, character.temp_hp
    successes, failures = character.death_save_successes, character.death_save_failures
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
        wound = amount - absorbed
        if character.role != "npc":
            successes, failures = rules.death_saves_after_damage(
                hp, wound, hp_max, successes, failures, critical=change.critical
            )
        hp = max(0, hp - wound)
        note = f"{name} takes {amount} damage{rolled}: {hp}/{hp_max} HP"
    if hp > 0:
        successes = failures = 0
    changed = character.model_copy(
        update={
            "hp_current": hp,
            "temp_hp": temp_hp,
            "death_save_successes": successes,
            "death_save_failures": failures,
        }
    )
    if change.type == "damage" and hp == 0:
        note += f", {_describe_condition(changed)}"
    return changed, with_dice(note, change, roll)


def _stabilize(character: Character) -> tuple[Character, str | None]:
    if character_service.condition(character) != "dying":
        return character, None
    update = {"death_save_successes": rules.DEATH_SAVES, "death_save_failures": 0}
    return character.model_copy(update=update), f"{character.name} is stable"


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


def _feature_key(name: str) -> str:
    """Models often write a curly apostrophe, as in Monk’s Focus."""
    return name_key(name.replace("’", "'"))


def _use_feature(character: Character, use: FeatureUse) -> tuple[Character, str | None]:
    """Features without limited uses are ignored, as there is nothing to count."""
    for name, uses in character_service.feature_uses(character).items():
        if _feature_key(name) != _feature_key(use.feature):
            continue
        used = character.features_used.get(name, 0)
        left = max(0, uses.max - used)
        if use.amount > left:
            return character, f"{character.name} has {left or 'no'} {name} left"
        counts = {**character.features_used, name: used + use.amount}
        return character.model_copy(update={"features_used": counts}), None
    return character, None


def _award_xp(character: Character, award: int) -> tuple[Character, int]:
    gained = min(award, rules.max_xp_award(character.level), MAX_XP - character.xp)
    return character.model_copy(update={"xp": character.xp + gained}), gained


def apply_changes(conn: sqlite3.Connection, changes: StateChanges) -> list[str]:
    """Update the sheets and return lines telling the player what happened."""
    before = {name_key(item.name): item for item in character_service.read_all(conn)}
    party, notes = dict(before), []
    steps = [(change, _change_hp) for change in changes.hp_changes]
    steps += [(use, _use_slot) for use in changes.spell_slots_used]
    steps += [(use, _use_feature) for use in changes.features_used]
    for change, step in steps:
        key = name_key(change.character)
        if key in party:
            party[key], note = step(party[key], change)
            if note:
                notes.append(note)
    # After the damage, as help comes to someone who is already down.
    for name in changes.stabilized:
        key = name_key(name)
        if key in party:
            party[key], note = _stabilize(party[key])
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
