from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    TypeAdapter,
    ValidationError,
)

from app.schemas.character import CharacterOut
from app.schemas.combat import CombatOut
from app.schemas.common import Name, Note, StrictModel
from app.schemas.dice import Dice
from app.schemas.quest import QuestOut
from app.schemas.relationship import RelationshipOut
from app.schemas.scene_image import TurnImageOut
from app.schemas.state import MAX_AMOUNT, CurrencyDelta

Quantity = Annotated[int, Field(ge=1, le=MAX_AMOUNT)]
NoteText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)
]


# --- Turns -------------------------------------------------------------------


ClientTurnId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9-]{8,64}$")]


class TurnRequest(StrictModel):
    """One player turn. Resending the same client_turn_id never plays it twice."""

    client_turn_id: ClientTurnId
    text: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)
    ]
    # An instruction to the Dungeon Master that no character says aloud.
    ooc: bool = False


class TurnEdit(StrictModel):
    """New texts for the Dungeon Master's messages, by their place in the turn."""

    messages: dict[
        Annotated[int, Field(ge=0)],
        Annotated[
            str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20_000)
        ],
    ] = Field(min_length=1, max_length=200)


_dice = TypeAdapter(list[Dice])


def _readable_dice(value: Any) -> Any:
    """Dice are stored as JSON. In an imported campaign that may be anything."""
    if not isinstance(value, str):
        return value
    try:
        return _dice.validate_json(value)
    except ValidationError:
        return []


class MessageOut(BaseModel):
    speaker: str
    type: Literal["narration", "character", "dice_check"]
    action: str | None
    text: str
    # Rolled already. The page may show them roll, but only ever to these results.
    dice: Annotated[list[Dice], BeforeValidator(_readable_dice)] = Field(default_factory=list)


class TurnOut(BaseModel):
    id: int
    client_turn_id: str
    status: Literal["pending", "complete", "failed"]
    kind: Literal["play", "short_rest", "long_rest", "ooc"]
    player_text: str
    # None until answered, and for a rest without the Dungeon Master.
    parse_status: str | None
    error: str | None
    # A warning about a completed turn, such as a reply that was cut off.
    note: str | None = None
    created_at: str
    messages: list[MessageOut]
    image: TurnImageOut | None
    # A picture is being made, also while an earlier one is still shown.
    image_pending: bool


class TurnPage(BaseModel):
    """Turns in the order they were played."""

    turns: list[TurnOut]
    has_more: bool


class UndoRequest(StrictModel):
    # Consent to losing the player's own edits, asked for with edits_would_be_lost.
    discard_edits: bool = False


class RegenerateRequest(UndoRequest):
    # Of the new turn; the one it replaces is named in the path.
    client_turn_id: ClientTurnId


class UndoOut(BaseModel):
    """The turn that can be undone, and what the player would lose by it."""

    client_turn_id: str
    warning: str | None


# --- State -------------------------------------------------------------------


class CoinChange(CurrencyDelta):
    """Coins the player adds, or removes with negative amounts."""

    model_config = ConfigDict(extra="forbid")


class CoinsOut(BaseModel):
    total_cp: int
    pp: int
    gp: int
    sp: int
    cp: int
    label: str


class ItemCreate(StrictModel):
    name: Name
    quantity: Quantity = 1
    note: Note = ""


class ItemUpdate(StrictModel):
    """Partial update; read with exclude_unset, so the defaults are never stored."""

    name: Name = ""
    quantity: Quantity = 1
    note: Note = ""


class ItemOut(BaseModel):
    id: int
    name: str
    quantity: int
    note: str


class NpcOut(BaseModel):
    id: int
    name: str
    name_key: str
    note: str


class StateOut(BaseModel):
    """What the game page shows around the story. The journal is fetched separately."""

    coins: CoinsOut
    in_combat: bool
    # None without a fight.
    combat: CombatOut | None
    ambience: str | None
    items: list[ItemOut]
    npcs: list[NpcOut]
    relationships: list[RelationshipOut]
    characters: list[CharacterOut]
    quests: list[QuestOut]
    # The newest entry by the Dungeon Master, so the page can tell when one is added.
    latest_journal_id: int | None
    # None if there is no turn to undo, or its saved state is missing or damaged.
    undo: UndoOut | None


class NoteRequest(StrictModel):
    text: NoteText


class JournalEntryOut(BaseModel):
    id: int
    turn_id: int | None
    is_player_note: bool
    text: str
    created_at: str


class JournalPage(BaseModel):
    """Journal entries, newest first."""

    entries: list[JournalEntryOut]
    has_more: bool
