"""Campaign state: the changes an LLM may request and the snapshots we store."""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator, Field, StringConstraints

from app.schemas.common import LlmModel

MAX_AMOUNT = 1_000_000

Name = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)
]
Note = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]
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
    disposition_delta: Annotated[int, Field(ge=-200, le=200)] = 0
    note: Note | None = None


def _item_from_string(value: Any) -> Any:
    return {"name": value} if isinstance(value, str) else value


Items = list[Annotated[ItemChange, BeforeValidator(_item_from_string)]]


class StateChanges(LlmModel):
    currency_delta: CurrencyDelta = Field(default_factory=CurrencyDelta)
    add_items: Items = Field(default_factory=list)
    remove_items: Items = Field(default_factory=list)
    journal_entry: JournalText | None = None
    npc_updates: list[NpcUpdate] = Field(default_factory=list)
    in_combat: bool | None = None
    ambience: str | None = None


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
    disposition: int
    note: str


class JournalEntry(BaseModel):
    id: int
    turn_id: int | None
    text: str
    created_at: str


class CampaignState(BaseModel):
    """The complete mutable state, also stored as JSON in turns.state_before."""

    total_cp: int = 0
    in_combat: bool = False
    ambience: str | None = None
    items: list[InventoryItem]
    npcs: list[Npc]
    journal: list[JournalEntry]
