from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, StringConstraints

from app.schemas.common import StrictModel

MAX_SUMMARY = 8_000


class SummaryEdit(StrictModel):
    text: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_SUMMARY)
    ]


class SummaryOut(BaseModel):
    """The story up to and including a turn. Empty, without a turn, if there is none yet."""

    text: str
    turn_id: int | None
