"""Character sheets: as stored, as edited by the player and as shown.

Imported campaigns and snapshots are untrusted, so everything read from a database goes
through Character.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    Field,
    StringConstraints,
    model_validator,
)

from app.schemas.common import Name, Note, StrictModel
from app.services.rules_engine import (
    ABILITIES,
    CLASSES,
    DEATH_SAVES,
    MAX_LEVEL,
    SKILLS,
    Condition,
    FeatOption,
)

MAX_XP = 10**9
MAX_HP = 9999
MAX_ENTRIES = 500

Role = Literal["pc", "companion", "npc"]
Ability = Literal["STR", "DEX", "CON", "INT", "WIS", "CHA"]
Disposition = Literal["hostile", "wary", "neutral", "friendly", "allied"]
# Who a character is, which only the player changes. Undoing a turn leaves these alone.
PROFILE_FIELDS = (
    "species",
    "languages",
    "backstory",
    "personality",
    "secrets",
    "starting_disposition",
    "romanceable",
    "lora_name",
    "lora_trigger",
    "lora_weight",
)
DEFAULT_LORA_WEIGHT = 0.8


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


def _blank_as_none(value: object) -> object:
    return None if isinstance(value, str) and not value.strip() else value


def _one_line(value: str) -> str:
    if not value.isprintable():
        raise ValueError("Must be a single line of text")
    return value


def _lora_file(value: str) -> str:
    """A name as ComfyUI lists it, possibly in a subfolder, but never outside its folder."""
    parts = value.replace("\\", "/").split("/")
    if not value.endswith(".safetensors") or ":" in value or {"", ".", ".."} & set(parts):
        raise ValueError("The LoRA must be a .safetensors file in ComfyUI's LoRA folder")
    return value


LoraName = Annotated[
    Annotated[
        str,
        StringConstraints(strip_whitespace=True, max_length=200),
        AfterValidator(_one_line),
        AfterValidator(_lora_file),
    ]
    | None,
    BeforeValidator(_blank_as_none),
]
LoraTrigger = Annotated[
    Annotated[
        str, StringConstraints(strip_whitespace=True, max_length=120), AfterValidator(_one_line)
    ]
    | None,
    BeforeValidator(_blank_as_none),
]
LoraWeight = Annotated[float, Field(ge=0, le=2)]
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


# Species outside the SRD are allowed, like subclasses. Empty means not chosen.
Species = Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)]
Languages = Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)]
Saves = Annotated[list[Ability], AfterValidator(_no_duplicates)]
ArmorClass = Annotated[int, Field(ge=0, le=99)]
MaxHitPoints = Annotated[int, Field(ge=1, le=MAX_HP)]
Experience = Annotated[int, Field(ge=0, le=MAX_XP)]
HitDice = Annotated[int, Field(ge=0, le=MAX_LEVEL)]
DeathSaves = Annotated[int, Field(ge=0, le=DEATH_SAVES)]
Features = Annotated[list[Name], Field(max_length=MAX_ENTRIES)]
# Used slots per spell level. How many there are follows from class and level.
UsedSlots = dict[Annotated[int, Field(ge=1, le=9)], Annotated[int, Field(ge=0, le=9)]]
# Used uses per feature. The largest pool is Lay On Hands, with 100 points at level 20.
UsedFeatures = Annotated[
    dict[Name, Annotated[int, Field(ge=0, le=100)]], Field(max_length=MAX_ENTRIES)
]


class Spell(BaseModel):
    """The level is stored because spells outside the SRD are allowed. 0 is a cantrip."""

    name: Name
    level: Annotated[int, Field(ge=0, le=9)]


Spells = Annotated[list[Spell], Field(max_length=MAX_ENTRIES)]


Increases = dict[Ability, Annotated[int, Field(ge=1, le=2)]]


class LevelChoice(BaseModel):
    """A feat chosen at a level, and the ability scores it raised."""

    level: Level
    feat: Name
    increases: Increases = Field(default_factory=dict)


class Character(BaseModel):
    id: int
    name: Name
    role: Role
    class_name: ClassName
    subclass: Name | None = None
    level: Level = 1
    xp: Experience = 0
    hp_current: HitPoints
    hp_max: MaxHitPoints
    temp_hp: HitPoints = 0
    ac: ArmorClass = 10
    hit_dice_remaining: HitDice
    abilities: Abilities
    skill_proficiencies: Skills = Field(default_factory=list)
    expertise: Skills = Field(default_factory=list)
    save_proficiencies: Saves = Field(default_factory=list)
    unlocked_features: Features = Field(default_factory=list)
    spells: Spells = Field(default_factory=list)
    spell_slots_used: UsedSlots = Field(default_factory=dict)
    level_choices: list[LevelChoice] = Field(default_factory=list, max_length=MAX_ENTRIES)
    visual_prompt: Note = ""
    avatar_path: AvatarPath | None = None
    trust_note: Note = ""
    # Missing in snapshots made before migration v6.
    death_save_successes: DeathSaves = 0
    death_save_failures: DeathSaves = 0
    # Missing in snapshots made before migration v9.
    features_used: UsedFeatures = Field(default_factory=dict)
    # PROFILE_FIELDS, missing in snapshots made before migration v14.
    species: Species = ""
    languages: Languages = ""
    backstory: Note = ""
    personality: Note = ""
    secrets: Note = ""
    # These two only matter for companions.
    starting_disposition: Disposition = "neutral"
    romanceable: bool = False
    # Missing in snapshots made before migration v18.
    lora_name: LoraName = None
    lora_trigger: LoraTrigger = None
    lora_weight: LoraWeight = DEFAULT_LORA_WEIGHT

    @model_validator(mode="after")
    def _check_together(self) -> Character:
        if self.hp_current > self.hp_max:
            raise ValueError("Current hit points are above the maximum")
        if self.death_save_successes or self.death_save_failures:
            if self.hp_current > 0:
                raise ValueError("Death saves are only made at 0 hit points")
            if self.role == "npc":
                raise ValueError("NPCs do not make death saves")
        if self.death_save_successes == self.death_save_failures == DEATH_SAVES:
            raise ValueError("A character cannot be both stable and dead")
        if self.hit_dice_remaining > self.level:
            raise ValueError("There is only one hit die per level")
        if not set(self.expertise) <= set(self.skill_proficiencies):
            raise ValueError("Expertise needs proficiency in the same skill")
        return self


# --- Requests and responses --------------------------------------------------


class CharacterCreate(StrictModel):
    """What the player chooses. The rules engine fills in the rest of the sheet."""

    name: Name
    role: Role = "pc"
    class_name: ClassName
    subclass: Name | None = None
    level: Level = 1
    abilities: Abilities
    # None means unarmored, which the rules engine calculates.
    ac: ArmorClass | None = None
    skill_proficiencies: Skills = Field(default_factory=list)
    expertise: Skills = Field(default_factory=list)
    spells: Spells = Field(default_factory=list)
    visual_prompt: Note = ""
    trust_note: Note = ""
    species: Species = ""
    languages: Languages = ""
    backstory: Note = ""
    personality: Note = ""
    secrets: Note = ""
    starting_disposition: Disposition = "neutral"
    romanceable: bool = False
    lora_name: LoraName = None
    lora_trigger: LoraTrigger = None
    lora_weight: LoraWeight = DEFAULT_LORA_WEIGHT


class PartyMemberCreate(CharacterCreate):
    """Someone who is in the party when a campaign is created."""

    role: Literal["pc", "companion"] = "pc"


class CharacterUpdate(StrictModel):
    """Partial update; read with exclude_unset, so the defaults are never stored.

    Class and level are left out: the rest of the sheet follows from them.
    """

    name: Name = ""
    role: Role = "pc"
    subclass: Name | None = None
    xp: Experience = 0
    hp_current: HitPoints = 0
    hp_max: MaxHitPoints = 1
    temp_hp: HitPoints = 0
    ac: ArmorClass = 10
    hit_dice_remaining: HitDice = 0
    abilities: Abilities = Field(default_factory=dict)
    skill_proficiencies: Skills = Field(default_factory=list)
    expertise: Skills = Field(default_factory=list)
    save_proficiencies: Saves = Field(default_factory=list)
    unlocked_features: Features = Field(default_factory=list)
    spells: Spells = Field(default_factory=list)
    spell_slots_used: UsedSlots = Field(default_factory=dict)
    visual_prompt: Note = ""
    trust_note: Note = ""
    death_save_successes: DeathSaves = 0
    death_save_failures: DeathSaves = 0
    features_used: UsedFeatures = Field(default_factory=dict)
    species: Species = ""
    languages: Languages = ""
    backstory: Note = ""
    personality: Note = ""
    secrets: Note = ""
    starting_disposition: Disposition = "neutral"
    romanceable: bool = False
    lora_name: LoraName = None
    lora_trigger: LoraTrigger = None
    lora_weight: LoraWeight = DEFAULT_LORA_WEIGHT


class LevelUpRequest(StrictModel):
    """The choices for one level. to_level makes sending it twice harmless."""

    to_level: Annotated[int, Field(ge=2, le=MAX_LEVEL)]
    subclass: Name | None = None
    feat: Name | None = None
    increases: Increases = Field(default_factory=dict)
    spells: Spells = Field(default_factory=list)


class LevelUpOut(BaseModel):
    """What the next level brings and which choices it needs."""

    to_level: int
    # Without enough XP, levelling up is a milestone.
    has_enough_xp: bool
    # Before any increase of Constitution.
    hit_points: int
    features: list[str]
    needs_subclass: bool
    needs_feat: bool
    feats: dict[str, FeatOption]
    # Suggestions, as features and feats can add more spells.
    new_cantrips: int
    new_spells: int
    highest_spell_level: int


class SlotsOut(BaseModel):
    current: int
    max: int


class CharacterOut(Character):
    """A sheet together with the values the rules engine calculates from it."""

    condition: Condition
    bloodied: bool
    # Size, speed and traits. Empty for species outside the SRD.
    species_traits: list[str]
    proficiency_bonus: int
    ability_modifiers: dict[str, int]
    skills: dict[str, int]
    saves: dict[str, int]
    spell_slots: dict[int, SlotsOut]
    # Only features with limited uses.
    feature_uses: dict[str, SlotsOut]
    # None for classes that do not cast spells.
    spell_attack: int | None
    spell_save_dc: int | None
    # None at the highest level.
    next_level_xp: int | None
    can_level_up: bool


class PaintedOut(CharacterOut):
    """A sheet with a portrait that was just painted."""

    # Such as that another image model was used. Not stored.
    note: str | None = None
