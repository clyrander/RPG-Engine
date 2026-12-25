"""Rests: what the player asks for, and what is stored on the turn."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints

from app.schemas.character import MAX_LEVEL
from app.schemas.common import StrictModel
from app.schemas.game import ClientTurnId

RestKind = Literal["short_rest", "long_rest"]
HIT_DIE_ROLLS = Annotated[list[Annotated[int, Field(ge=1, le=12)]], Field(max_length=MAX_LEVEL)]


class RestRequest(StrictModel):
    """A rest is a turn. Resending the same client_turn_id never rests twice."""

    client_turn_id: ClientTurnId
    kind: RestKind
    # Hit Dice to spend in a Short Rest, by character id.
    hit_dice: dict[int, Annotated[int, Field(ge=0, le=MAX_LEVEL)]] = Field(
        default_factory=dict, max_length=100
    )
    # Use features such as Arcane Recovery in a Short Rest.
    recover: bool = False
    # Whether the Dungeon Master plays the scene. Without it no LLM is called.
    narrate: bool = False
    text: Annotated[str, StringConstraints(strip_whitespace=True, max_length=8000)] = ""


class Rest(BaseModel):
    """A rest as stored. The rolls are kept, so that a rest cannot be rerolled."""

    kind: RestKind
    rolls: dict[int, HIT_DIE_ROLLS] = Field(default_factory=dict)
    recover: bool = False
    narrate: bool = False
