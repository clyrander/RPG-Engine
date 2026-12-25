"""Quests: as stored, as requested by the Dungeon Master and as edited by the player."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, StringConstraints, ValidationError

from app.schemas.common import LlmModel, Name, StrictModel

MAX_NOTE_LENGTH = 500
# More than this in one reply is noise.
MAX_UPDATES = 10

QuestStatus = Literal["active", "completed", "failed"]
QuestNote = Annotated[
    str, StringConstraints(strip_whitespace=True, max_length=MAX_NOTE_LENGTH)
]


# --- Requested by the LLM ----------------------------------------------------


def _known_status(value: Any) -> Any:
    """Anything unclear means that the quest goes on."""
    text = value.strip().lower() if isinstance(value, str) else ""
    text = {"complete": "completed", "done": "completed", "abandoned": "failed"}.get(text, text)
    return text if text in ("completed", "failed") else "active"


def _shortened(value: Any) -> Any:
    return " ".join(value.split())[:MAX_NOTE_LENGTH].strip() if isinstance(value, str) else None


class QuestUpdate(LlmModel):
    title: Name
    status: Annotated[QuestStatus, BeforeValidator(_known_status)] = "active"
    note: Annotated[str | None, BeforeValidator(_shortened)] = None


def _only_valid(value: Any) -> list[QuestUpdate]:
    """Leave out what cannot be read, so it does not cost the turn its other changes."""
    updates = []
    for item in value[:MAX_UPDATES] if isinstance(value, list) else []:
        try:
            updates.append(QuestUpdate.model_validate(item))
        except ValidationError:
            continue
    return updates


QuestUpdates = Annotated[list[QuestUpdate], BeforeValidator(_only_valid)]


# --- Stored ------------------------------------------------------------------


class Quest(BaseModel):
    id: int
    title: Name
    title_key: str
    status: QuestStatus
    note: QuestNote


# --- Requests and responses --------------------------------------------------


class QuestCreate(StrictModel):
    title: Name
    note: QuestNote = ""


class QuestEdit(StrictModel):
    """Partial update; read with exclude_unset, so the defaults are never stored."""

    title: Name = ""
    status: QuestStatus = "active"
    note: QuestNote = ""


class QuestOut(BaseModel):
    id: int
    title: str
    status: QuestStatus
    note: str
