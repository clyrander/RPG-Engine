"""Campaign state: the changes an LLM may request and the snapshots we store."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, BeforeValidator, Field, StringConstraints

from app.schemas.character import MAX_HP, Character
from app.schemas.combat import Combat, NewEnemy
from app.schemas.common import LlmModel, Name, Note
from app.schemas.notebook import Notebook
from app.schemas.quest import Quest, QuestUpdates
from app.schemas.relationship import Relationship, RelationshipUpdates
from app.schemas.world import Clock, Journeys, Landmark, Position, Realms, Rumor
from app.schemas.world_changes import HoursPassed, NewLandmarks, TravelChange
from app.services.rules_engine import parse_dice

MAX_AMOUNT = 1_000_000

JournalText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=4000)]
CoinDelta = Annotated[int, Field(ge=-MAX_AMOUNT, le=MAX_AMOUNT)]


# --- Requested changes -------------------------------------------------------


class CurrencyDelta(LlmModel):
    pp: CoinDelta = 0
    gp: CoinDelta = 0
    sp: CoinDelta = 0
    cp: CoinDelta = 0

    @property
    def total_cp(self) -> int:
        return self.pp * 1000 + self.gp * 100 + self.sp * 10 + self.cp


class ItemChange(LlmModel):
    name: Name
    quantity: Annotated[int, Field(ge=1, le=MAX_AMOUNT)] = 1
    note: Note | None = None


class NpcUpdate(LlmModel):
    name: Name
    note: Note | None = None


def _valid_dice(value: str) -> str:
    parse_dice(value)
    return value.strip()


class HpChange(LlmModel):
    character: Name
    type: Literal["damage", "healing", "temp_hp"]
    # A number or dice. The type gives the direction, so a minus sign adds nothing.
    amount: (
        Annotated[int, Field(ge=-MAX_HP, le=MAX_HP), AfterValidator(abs)]
        | Annotated[str, AfterValidator(_valid_dice)]
    )
    # Damage from a critical hit, which counts double at 0 hit points.
    critical: bool = False


class SlotUse(LlmModel):
    character: Name
    # 0 is a cantrip, which uses no slot.
    level: Annotated[int, Field(ge=0, le=9)]


class FeatureUse(LlmModel):
    character: Name
    feature: Name
    # Points, for features that are a pool of them.
    amount: Annotated[int, Field(ge=1, le=100)] = 1


def _item_from_string(value: Any) -> Any:
    return {"name": value} if isinstance(value, str) else value


Items = list[Annotated[ItemChange, BeforeValidator(_item_from_string)]]


def _name_from_object(value: Any) -> Any:
    """Accept {"character": "Name"} too, as the other changes look like that."""
    return value.get("character") if isinstance(value, dict) else value


CharacterNames = list[Annotated[Name, BeforeValidator(_name_from_object)]]


class StateChanges(LlmModel):
    currency_delta: CurrencyDelta = Field(default_factory=CurrencyDelta)
    add_items: Items = Field(default_factory=list)
    remove_items: Items = Field(default_factory=list)
    journal_entry: JournalText | None = None
    npc_updates: list[NpcUpdate] = Field(default_factory=list)
    relationship_updates: RelationshipUpdates = Field(default_factory=list)
    quest_updates: QuestUpdates = Field(default_factory=list)
    in_combat: bool | None = None
    # Those who join the fight, and those who flee or surrender.
    enemies: list[NewEnemy] = Field(default_factory=list)
    enemies_left: CharacterNames = Field(default_factory=list)
    ambience: str | None = None
    # For characters with a sheet and enemies in the fight.
    hp_changes: list[HpChange] = Field(default_factory=list)
    # Dying characters who were helped without regaining hit points.
    stabilized: CharacterNames = Field(default_factory=list)
    spell_slots_used: list[SlotUse] = Field(default_factory=list)
    features_used: list[FeatureUse] = Field(default_factory=list)
    # For each member of the party.
    xp_award: Annotated[int, Field(ge=0, le=MAX_AMOUNT)] = 0
    # Ignored while the world is off.
    travel: TravelChange = None
    new_landmarks: NewLandmarks = Field(default_factory=list)
    hours_passed: HoursPassed = None


# --- Stored state ------------------------------------------------------------


class InventoryItem(BaseModel):
    id: int
    name: str
    name_key: str
    quantity: int
    note: str


class Npc(BaseModel):
    id: int
    name: str
    name_key: str
    # Only used by snapshots from before relationships existed.
    disposition: int = 0
    note: str


class JournalEntry(BaseModel):
    id: int
    turn_id: int | None
    text: str
    created_at: str


class CampaignState(BaseModel):
    """The complete mutable state. Turns store it as JSON in state_before and state_after,
    with an empty journal."""

    total_cp: int = 0
    in_combat: bool = False
    # Empty without a fight. None only in snapshots made before migration v16.
    combat: Combat | None = None
    ambience: str | None = None
    items: list[InventoryItem]
    npcs: list[Npc]
    journal: list[JournalEntry]
    # None only in snapshots made before characters existed.
    characters: list[Character] | None = None
    # None only in snapshots made before migration v7, until they are loaded.
    relationships: list[Relationship] | None = None
    # None only in snapshots made before migration v10.
    quests: list[Quest] | None = None
    # Secret: never shown to the player. None only in snapshots made before migration v15.
    notebook: Notebook | None = None
    # The world. All None while it is off, and in snapshots made before migration v8. The
    # seed never changes, except when the player starts another world.
    world_seed: int | None = None
    position: Position | None = None
    clock: Clock | None = None
    landmarks: list[Landmark] | None = None
    realms: Realms | None = None
    rumors: list[Rumor] | None = None
    # Secret: never shown to the player. None also in snapshots made before migration v17.
    journeys: Journeys | None = None
