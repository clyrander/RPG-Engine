"""A character sheet as it is stored. Imported campaigns and snapshots are untrusted, so
everything read from a database goes through this model."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, Field, StringConstraints, model_validator

from app.schemas.common import Name, Note
from app.services.rules_engine import ABILITIES, CLASSES, MAX_LEVEL, SKILLS

MAX_XP = 10**9
MAX_HP = 9999
MAX_ENTRIES = 500

Role = Literal["pc", "companion", "npc"]
Ability = Literal["STR", "DEX", "CON", "INT", "WIS", "CHA"]


def _known_class(value: str) -> str:
    if value not in CLASSES:
        raise ValueError("Unknown class")
    return value


def _known_skill(value: str) -> str:
    if value not in SKILLS:
        raise ValueError("Unknown skill")
    return value


def _all_abilities(value: dict[Ability, int]) -> dict[Ability, int]:
    if len(value) != len(ABILITIES):
        raise ValueError("All six ability scores are needed")
    return value


def _no_duplicates(value: list[str]) -> list[str]:
    if len(value) != len(set(value)):
        raise ValueError("The same value is listed twice")
    return value


ClassName = Annotated[str, AfterValidator(_known_class)]
Level = Annotated[int, Field(ge=1, le=MAX_LEVEL)]
HitPoints = Annotated[int, Field(ge=0, le=MAX_HP)]
Abilities = Annotated[
    dict[Ability, Annotated[int, Field(ge=1, le=30)]], AfterValidator(_all_abilities)
]
Skills = Annotated[
    list[Annotated[str, AfterValidator(_known_skill)]], AfterValidator(_no_duplicates)
]
# Relative to the campaign's assets folder, so it can never point outside it.
AvatarPath = Annotated[
    str,
    StringConstraints(
        max_length=200, pattern=r"^[A-Za-z0-9_-]+(/[A-Za-z0-9_-]+)*\.(png|jpg|jpeg|webp)$"
    ),
]


class Spell(BaseModel):
    """The level is stored because spells outside the SRD are allowed. 0 is a cantrip."""

    name: Name
    level: Annotated[int, Field(ge=0, le=9)]


class LevelChoice(BaseModel):
    """A feat chosen at a level, and the ability scores it raised."""

    level: Level
    feat: Name
    increases: dict[Ability, Annotated[int, Field(ge=1, le=2)]] = Field(default_factory=dict)


class Character(BaseModel):
    id: int
    name: Name
    role: Role
    class_name: ClassName
    subclass: Name | None = None
    level: Level = 1
    xp: Annotated[int, Field(ge=0, le=MAX_XP)] = 0
    hp_current: HitPoints
    hp_max: Annotated[int, Field(ge=1, le=MAX_HP)]
    temp_hp: HitPoints = 0
    ac: Annotated[int, Field(ge=0, le=99)] = 10
    hit_dice_remaining: Annotated[int, Field(ge=0, le=MAX_LEVEL)]
    abilities: Abilities
    skill_proficiencies: Skills = Field(default_factory=list)
    expertise: Skills = Field(default_factory=list)
    save_proficiencies: Annotated[list[Ability], AfterValidator(_no_duplicates)] = Field(
        default_factory=list
    )
    unlocked_features: list[Name] = Field(default_factory=list, max_length=MAX_ENTRIES)
    spells: list[Spell] = Field(default_factory=list, max_length=MAX_ENTRIES)
    # Used slots per spell level. How many there are follows from class and level.
    spell_slots_used: dict[
        Annotated[int, Field(ge=1, le=9)], Annotated[int, Field(ge=0, le=9)]
    ] = Field(default_factory=dict)
    level_choices: list[LevelChoice] = Field(default_factory=list, max_length=MAX_ENTRIES)
    visual_prompt: Note = ""
    avatar_path: AvatarPath | None = None
    trust_note: Note = ""

    @model_validator(mode="after")
    def _check_together(self) -> Character:
        if self.hp_current > self.hp_max:
            raise ValueError("Current hit points are above the maximum")
        if self.hit_dice_remaining > self.level:
            raise ValueError("There is only one hit die per level")
        if not set(self.expertise) <= set(self.skill_proficiencies):
            raise ValueError("Expertise needs proficiency in the same skill")
        return self
