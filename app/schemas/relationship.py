"""How characters feel about each other: as stored, as requested and as shown.

Imported campaigns and snapshots are untrusted, so everything read from a database goes
through Relationship.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    Field,
    StringConstraints,
    ValidationError,
    model_validator,
)

from app.schemas.common import LlmModel, Name, StrictModel

MAX_SCORE = 10
MAX_MOOD = 4
MAX_EVENT_LENGTH = 300
# More than this in one reply is noise.
MAX_UPDATES = 30
PARTY = "party"

EventKind = Literal["minor", "major"]
Label = Literal["Hostile", "Wary", "Neutral", "Friendly", "Allied"]
Score = Annotated[int, Field(ge=-MAX_SCORE, le=MAX_SCORE)]
EventText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_EVENT_LENGTH)
]
TurnNumber = Annotated[int, Field(ge=0)]


# --- Requested by the LLM ----------------------------------------------------


def _known_kind(value: Any) -> Any:
    """Anything unclear is minor, as that fades again."""
    is_major = isinstance(value, str) and value.strip().lower() == "major"
    return "major" if is_major else "minor"


def _party_if_blank(value: Any) -> Any:
    return PARTY if isinstance(value, str) and not value.strip() else value


def _shortened(value: Any) -> Any:
    return " ".join(value.split())[:MAX_EVENT_LENGTH].strip() if isinstance(value, str) else value


class RelationshipUpdate(LlmModel):
    name: Name
    toward: Annotated[Name, BeforeValidator(_party_if_blank)] = PARTY
    # Any number is accepted here, as relationship_service limits the sum of a turn.
    delta: int = 0
    kind: Annotated[EventKind, BeforeValidator(_known_kind)] = "minor"
    event: Annotated[str, BeforeValidator(_shortened)] = ""


def _only_valid(value: Any) -> list[RelationshipUpdate]:
    """Leave out what cannot be read, so it does not cost the turn its other changes."""
    updates = []
    for item in value[:MAX_UPDATES] if isinstance(value, list) else []:
        try:
            updates.append(RelationshipUpdate.model_validate(item))
        except ValidationError:
            continue
    return updates


RelationshipUpdates = Annotated[list[RelationshipUpdate], BeforeValidator(_only_valid)]


# --- Stored ------------------------------------------------------------------


class RelationshipEvent(BaseModel):
    id: int
    kind: EventKind
    text: EventText
    turn_number: TurnNumber


class Relationship(BaseModel):
    """What one character feels about another, or about the party if target is empty."""

    id: int
    name: Name
    name_key: str
    target: Annotated[str, StringConstraints(max_length=120)] = ""
    target_key: str = ""
    # Lasting feelings, changed by major events and by the player.
    bond: Score = 0
    # Passing feelings as they were at mood_turn; they fade after that.
    mood: Annotated[int, Field(ge=-MAX_MOOD, le=MAX_MOOD)] = 0
    mood_turn: TurnNumber = 0
    events: list[RelationshipEvent] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_together(self) -> Relationship:
        if abs(self.bond + self.mood) > MAX_SCORE:
            raise ValueError("Bond and mood add up to too much")
        if self.name_key == self.target_key:
            raise ValueError("A character has a relationship with themselves")
        return self


# --- Requests and responses --------------------------------------------------


class RelationshipCreate(StrictModel):
    name: Name
    toward: Name = PARTY
    score: Score = 0


class RelationshipScore(StrictModel):
    score: Score


class EventCreate(StrictModel):
    kind: EventKind = "major"
    text: EventText


class EventOut(BaseModel):
    id: int
    kind: EventKind
    text: str


class RelationshipOut(BaseModel):
    """A relationship as it is now, after fading."""

    id: int
    name: str
    # For grouping by person, as the page cannot fold names the same way.
    name_key: str
    # None means the party.
    toward: str | None
    score: int
    bond: int
    mood: int
    label: Label
    events: list[EventOut]
