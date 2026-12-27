"""D&D 5e rules for levels 1-20, using the tables in app/data/srd_5e.json (SRD 5.2.1).

Pure calculations: no database, network or HTTP here. Class names, skills and abilities
are the keys used in the data file, and an unknown one raises KeyError, so callers
validate them first.
"""

from __future__ import annotations

import json
import re
import secrets
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from app.config import RESOURCE_ROOT

SRD: dict[str, Any] = json.loads(
    (RESOURCE_ROOT / "app" / "data" / "srd_5e.json").read_text(encoding="utf-8")
)
ABILITIES: tuple[str, ...] = tuple(SRD["abilities"])
SKILLS: dict[str, str] = SRD["skills"]
CLASSES: dict[str, dict[str, Any]] = SRD["classes"]
SPECIES: dict[str, dict[str, Any]] = SRD["species"]

MAX_LEVEL = 20
MAX_DICE = 100
# Successes to become stable, and failures to die.
DEATH_SAVES = 3
# The ability that Unarmored Defense adds to Dexterity.
UNARMORED_DEFENSE = {"Barbarian": "CON", "Monk": "WIS"}
DIE_SIZES = frozenset({4, 6, 8, 10, 12, 20, 100})

RollMode = Literal["normal", "advantage", "disadvantage"]
# "down" is an npc at 0 hit points, as they make no death saves.
Condition = Literal["up", "dying", "stable", "dead", "down"]

_DICE = re.compile(r"([0-9]{0,3})d([0-9]{1,3})(?:([+-])([0-9]{1,4}))?", re.IGNORECASE)
_USES = re.compile(r" \((?:one|two|three) uses?\)$")


def _check_level(level: int) -> None:
    if not 1 <= level <= MAX_LEVEL:
        raise ValueError(f"Level must be from 1 to {MAX_LEVEL}, got {level}")


# --- Levels and modifiers ----------------------------------------------------


def ability_modifier(score: int) -> int:
    return (score - 10) // 2


def proficiency_bonus(level: int) -> int:
    _check_level(level)
    return 2 + (level - 1) // 4


def xp_for_level(level: int) -> int:
    _check_level(level)
    return SRD["xp_thresholds"][level - 1]


def level_for_xp(xp: int) -> int:
    """The level this much XP is enough for, which may be above the current level."""
    return max(1, sum(xp >= threshold for threshold in SRD["xp_thresholds"]))


def max_xp_award(level: int) -> int:
    """The most XP one turn may give: half of what the level takes. Our own limit."""
    start = min(level, MAX_LEVEL - 1)
    return (xp_for_level(start + 1) - xp_for_level(start)) // 2


def skill_modifier(
    skill: str,
    abilities: Mapping[str, int],
    level: int,
    *,
    proficient: bool = False,
    expertise: bool = False,
) -> int:
    """Expertise doubles the proficiency bonus, and only counts with proficiency."""
    times = (2 if expertise else 1) if proficient else 0
    return ability_modifier(abilities[SKILLS[skill]]) + times * proficiency_bonus(level)


def save_modifier(
    ability: str, abilities: Mapping[str, int], level: int, *, proficient: bool = False
) -> int:
    return ability_modifier(abilities[ability]) + proficient * proficiency_bonus(level)


# --- Species -----------------------------------------------------------------


def species_traits(species: str) -> list[str]:
    """Size, speed and traits, without automatic effects. A species of one's own has none."""
    entry = SPECIES.get(species)
    if entry is None:
        return []
    return [f"Size: {entry['size']}", f"Speed: {entry['speed']} ft.", *entry["traits"]]


# --- Classes -----------------------------------------------------------------


def max_hit_points(class_name: str, level: int, constitution: int) -> int:
    """The full hit die at level 1, then the fixed value for each level after it."""
    _check_level(level)
    die, modifier = CLASSES[class_name]["hit_die"], ability_modifier(constitution)
    return max(1, die + modifier) + (level - 1) * max(1, die // 2 + 1 + modifier)


def unarmored_armor_class(class_name: str, abilities: Mapping[str, int]) -> int:
    """Without armor or a shield, including the Unarmored Defense of two classes."""
    counted = ["DEX"]
    if class_name in UNARMORED_DEFENSE:
        counted.append(UNARMORED_DEFENSE[class_name])
    return 10 + sum(ability_modifier(abilities[ability]) for ability in counted)


def class_features(class_name: str, level: int, subclass: str | None = None) -> list[str]:
    """Features gained up to a level. A subclass that is not in the SRD adds none.

    Choices such as feats are left out, as they differ between characters.
    """
    _check_level(level)
    entry = CLASSES[class_name]
    sources = (entry["features"], entry["subclasses"].get(subclass, {}))
    # Keyed without the number of uses, so "(two uses)" replaces "(one use)".
    gained: dict[str, str] = {}
    for reached in range(1, level + 1):
        for source in sources:
            for feature in source.get(str(reached), ()):
                gained[_USES.sub("", feature)] = feature
    return list(gained.values())


@dataclass(frozen=True)
class FeatureUses:
    """How often a feature can be used, and how many uses a Short Rest gives back."""

    max: int
    short_rest: int


def feature_uses(
    class_name: str, level: int, abilities: Mapping[str, int], features: Collection[str]
) -> dict[str, FeatureUses]:
    """The features among these with limited uses. A Long Rest gives back all of them.

    Pools of points, such as Lay On Hands, count each point as a use.
    """
    _check_level(level)
    held = {_USES.sub("", feature) for feature in features}
    found = {}
    for name, entry in CLASSES[class_name].get("uses", {}).items():
        if name not in held:
            continue
        if "ability" in entry:
            count = max(1, ability_modifier(abilities[entry["ability"]]))
        elif "per_level" in entry:
            count = entry["per_level"] * level
        else:
            reached = [uses for start, uses in entry["levels"].items() if level >= int(start)]
            count = max(reached, default=0)
        if count:
            reached_level = level >= entry.get("short_rest_level", 1)
            regained = entry.get("short_rest", 0) if reached_level else 0
            found[name] = FeatureUses(count, count if regained == "all" else regained)
    return found


@dataclass(frozen=True)
class FeatOption:
    """The abilities a feat can still raise, by how much in total and up to which score."""

    abilities: tuple[str, ...]
    increase: int
    max_score: int


def available_feats(
    abilities: Mapping[str, int], level: int, features: Collection[str], taken: Collection[str]
) -> dict[str, FeatOption]:
    """SRD feats whose prerequisites are met."""
    options = {}
    for name, feat in SRD["feats"].items():
        best = max((abilities[ability] for ability in feat["abilities"]), default=0)
        if (
            level < feat["min_level"]
            or best < feat.get("min_score", 0)
            or ("requires" in feat and feat["requires"] not in features)
            or (name in taken and not feat["repeatable"])
        ):
            continue
        room = {a: feat["max_score"] - abilities[a] for a in feat["abilities"]}
        room = {ability: points for ability, points in room.items() if points > 0}
        # Scores near the maximum may leave room for less than the full increase.
        increase = min(feat["increase"], sum(room.values()))
        options[name] = FeatOption(tuple(room), increase, feat["max_score"])
    return options


# --- Spells ------------------------------------------------------------------


def spell_slots(class_name: str, level: int) -> dict[int, int]:
    """Slots per spell level, leaving out levels without any."""
    _check_level(level)
    casting = CLASSES[class_name].get("spellcasting")
    if casting is None:
        return {}
    row = SRD["spell_slots"][casting["slots"]][level - 1]
    return {spell_level: count for spell_level, count in enumerate(row, start=1) if count}


def _has_mystic_arcanum(class_name: str, level: int) -> bool:
    """Warlocks learn spells above their slot level from level 11."""
    casting = CLASSES[class_name].get("spellcasting")
    return casting is not None and casting["slots"] == "pact" and level >= 11


def highest_spell_level(class_name: str, level: int) -> int:
    """0 for classes that do not cast spells."""
    if _has_mystic_arcanum(class_name, level):
        return min(9, (level + 1) // 2)
    return max(spell_slots(class_name, level), default=0)


def spells_gained(class_name: str, level: int) -> tuple[int, int]:
    """How many new cantrips and other spells come with reaching a level above 1."""
    _check_level(level - 1)
    _check_level(level)
    casting = CLASSES[class_name].get("spellcasting")
    if casting is None:
        return 0, 0
    cantrips, spells = (
        casting[table][level - 1] - casting[table][level - 2] for table in ("cantrips", "prepared")
    )
    if class_name == "Wizard":
        spells = 2  # added to the spellbook, which holds more than is prepared
    elif _has_mystic_arcanum(class_name, level):
        spells += highest_spell_level(class_name, level) > highest_spell_level(
            class_name, level - 1
        )
    return cantrips, spells


def spell_attack_modifier(
    class_name: str, abilities: Mapping[str, int], level: int
) -> int | None:
    """None for classes that do not cast spells."""
    casting = CLASSES[class_name].get("spellcasting")
    if casting is None:
        return None
    return ability_modifier(abilities[casting["ability"]]) + proficiency_bonus(level)


def spell_save_dc(class_name: str, abilities: Mapping[str, int], level: int) -> int | None:
    modifier = spell_attack_modifier(class_name, abilities, level)
    return None if modifier is None else 8 + modifier


# --- Hit points and death saving throws --------------------------------------


def is_bloodied(hit_points: int, max_hit_points: int) -> bool:
    """At half the hit points or fewer, but still standing."""
    return 0 < hit_points <= max_hit_points // 2


def condition(hit_points: int, successes: int, failures: int) -> Condition:
    if hit_points > 0:
        return "up"
    if failures >= DEATH_SAVES:
        return "dead"
    return "stable" if successes >= DEATH_SAVES else "dying"


def death_save(natural: int, successes: int, failures: int) -> tuple[int, int, int]:
    """Hit points, successes and failures after a dying character's d20 roll."""
    if natural == 20:
        return 1, 0, 0
    if natural >= 10:
        successes += 1
        # Becoming stable clears the failures.
        return 0, successes, 0 if successes >= DEATH_SAVES else failures
    return 0, successes, min(DEATH_SAVES, failures + (2 if natural == 1 else 1))


def death_saves_after_damage(
    hit_points: int,
    damage: int,
    max_hit_points: int,
    successes: int,
    failures: int,
    *,
    critical: bool = False,
) -> tuple[int, int]:
    """Successes and failures after damage. hit_points is the number before it.

    Damage left over at 0 hit points kills at once if it reaches the maximum.
    """
    if damage - hit_points >= max_hit_points:
        return 0, DEATH_SAVES
    if hit_points > 0 or damage <= 0:
        return successes, failures
    if successes >= DEATH_SAVES:
        # No longer stable, so the saves start over.
        successes, failures = 0, 0
    return successes, min(DEATH_SAVES, failures + (2 if critical else 1))


# --- Dice --------------------------------------------------------------------


@dataclass(frozen=True)
class CheckResult:
    natural: int
    modifier: int
    total: int
    dc: int
    success: bool
    critical: bool


def rolls_needed(mode: RollMode) -> int:
    return 1 if mode == "normal" else 2


def resolve_check(
    rolls: Sequence[int],
    modifier: int,
    dc: int,
    *,
    mode: RollMode = "normal",
    is_attack: bool = False,
) -> CheckResult:
    """Compare d20 rolls that were already made with a DC, or an AC for attacks.

    Only attacks always hit on a 20 and miss on a 1.
    """
    if len(rolls) != rolls_needed(mode):
        raise ValueError(f"{mode} needs {rolls_needed(mode)} rolls, got {len(rolls)}")
    natural = min(rolls) if mode == "disadvantage" else max(rolls)
    total = natural + modifier
    critical = is_attack and natural == 20
    success = critical or (total >= dc and not (is_attack and natural == 1))
    return CheckResult(natural, modifier, total, dc, success, critical)


@dataclass(frozen=True)
class DiceRoll:
    rolls: tuple[int, ...]
    modifier: int

    @property
    def total(self) -> int:
        return sum(self.rolls) + self.modifier


def parse_dice(notation: str) -> tuple[int, int, int]:
    """Count, sides and modifier of dice like 2d6+3. Anything else raises ValueError."""
    match = _DICE.fullmatch("".join(notation.split()))
    if match is None:
        raise ValueError("Dice must be written like 2d6+3")
    count, sides = int(match[1] or 1), int(match[2])
    if not 1 <= count <= MAX_DICE or sides not in DIE_SIZES:
        raise ValueError(f"Use 1 to {MAX_DICE} dice with {sorted(DIE_SIZES)} sides")
    return count, sides, int(match[4] or 0) * (-1 if match[3] == "-" else 1)


def roll_dice(notation: str) -> DiceRoll:
    # The dice do not hate you. They have not been told who you are.
    count, sides, modifier = parse_dice(notation)
    return DiceRoll(tuple(secrets.randbelow(sides) + 1 for _ in range(count)), modifier)
