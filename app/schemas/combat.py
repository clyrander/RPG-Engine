"""A fight: as stored, as requested by the Dungeon Master and as shown.

Party members are only named by id, so their hit points stay on their sheets. Whether
someone is bloodied or defeated follows from the hit points and is never stored.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, model_validator

from app.schemas.character import MAX_HP, ArmorClass, HitPoints, MaxHitPoints
from app.schemas.common import LlmModel, Name, StrictModel
from app.services.names import name_key

# More than this in one fight would fill the screen and the prompt.
MAX_ENEMIES = 20

# The highest id and round. Only an imported fight could come near it.
Count = Annotated[int, Field(ge=1, le=10**9)]


# --- Requested by the LLM ----------------------------------------------------


class NewEnemy(LlmModel):
    # Leaves room for the number that enemies of the same name get.
    name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)
    ]
    count: Annotated[int, Field(ge=1, le=MAX_ENEMIES)] = 1
    # For each of them.
    hp: MaxHitPoints
    ac: ArmorClass | None = None
    # The bonus. The app rolls.
    initiative: Annotated[int, Field(ge=-20, le=30)] = 0


# --- Stored ------------------------------------------------------------------


class Monster(BaseModel):
    """An enemy without a sheet, who only exists during the fight."""

    name: Name
    hp_current: HitPoints
    hp_max: MaxHitPoints
    ac: ArmorClass | None = None

    @model_validator(mode="after")
    def _check_together(self) -> Monster:
        if self.hp_current > self.hp_max:
            raise ValueError("Current hit points are above the maximum")
        return self


class Combatant(BaseModel):
    id: Count
    # The total, after the roll.
    initiative: Annotated[int, Field(ge=-100, le=100)]
    # Exactly one of these two.
    character_id: int | None = None
    monster: Monster | None = None
    # Fled, surrendered or was taken out of the fight in another way.
    left: bool = False

    @model_validator(mode="after")
    def _check_together(self) -> Combatant:
        if (self.character_id is None) == (self.monster is None):
            raise ValueError("A combatant is either a character or a monster")
        return self


class Combat(BaseModel):
    """The fight going on. Without one it is empty."""

    round: Count = 1
    # Whose turn it is. They may be unable to act by now; see combat_service.current().
    active_id: int | None = None
    next_id: Count = 1
    combatants: list[Combatant] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_together(self) -> Combat:
        ids = [item.id for item in self.combatants]
        sheets = [item.character_id for item in self.combatants if item.monster is None]
        names = [name_key(item.monster.name) for item in self.combatants if item.monster]
        if any(len(values) != len(set(values)) for values in (ids, sheets, names)):
            raise ValueError("The same combatant is listed twice")
        if len(names) > MAX_ENEMIES:
            raise ValueError("There are too many enemies")
        if self.active_id is not None and self.active_id not in ids:
            raise ValueError("The active combatant is not in the fight")
        if self.next_id <= max(ids, default=0):
            raise ValueError("The next id is already in use")
        return self


# --- Requests and responses --------------------------------------------------


class EnemyHpChange(StrictModel):
    """Hit points to add, or remove with a negative number. The total is not shown."""

    delta: Annotated[int, Field(ge=-MAX_HP, le=MAX_HP)]


class CombatantOut(BaseModel):
    """Never the hit points or armor class of an enemy, which only the app knows."""

    id: int
    character_id: int | None
    name: str
    is_enemy: bool
    initiative: int
    is_active: bool
    # The last four are for characters at 0 hit points; see rules_engine.Condition.
    status: Literal[
        "up", "bloodied", "defeated", "left", "dying", "stable", "dead", "down"
    ]


class CombatOut(BaseModel):
    round: int
    # In turn order.
    combatants: list[CombatantOut]
