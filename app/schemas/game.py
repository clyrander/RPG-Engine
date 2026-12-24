from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, StringConstraints

from app.schemas.common import StrictModel


class TurnRequest(StrictModel):
    """One player turn. Resending the same client_turn_id never plays it twice."""

    client_turn_id: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9-]{8,64}$")]
    text: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)
    ]


class MessageOut(BaseModel):
    speaker: str
    type: Literal["narration", "character", "dice_check"]
    action: str | None
    text: str


class TurnOut(BaseModel):
    id: int
    client_turn_id: str
    status: Literal["pending", "complete", "failed"]
    player_text: str
    parse_status: str | None
    error: str | None
    created_at: str
    messages: list[MessageOut]


class TurnPage(BaseModel):
    """Turns in the order they were played."""

    turns: list[TurnOut]
    has_more: bool
