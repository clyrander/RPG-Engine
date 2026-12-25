"""Dice as data, so that the page can show them roll. The results are already decided."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Annotated

from pydantic import BaseModel, Field


class Dice(BaseModel):
    sides: Annotated[int, Field(ge=2, le=100)]
    rolls: Annotated[list[Annotated[int, Field(ge=1, le=100)]], Field(max_length=100)]


class Rolled(str):
    """A line for the player that came from dice, together with those dice."""

    dice: list[Dice]

    def __new__(cls, text: str, sides: int, rolls: Sequence[int]) -> Rolled:
        line = super().__new__(cls, text)
        line.dice = [Dice(sides=sides, rolls=list(rolls))]
        return line
