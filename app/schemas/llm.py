"""The reply we ask the LLM for, after parsing."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, StringConstraints, model_validator

from app.schemas.common import LlmModel
from app.schemas.state import StateChanges

DM_SPEAKER = "DM"
MESSAGE_TYPES = ("narration", "character", "dice_check")

Text = Annotated[str, StringConstraints(strip_whitespace=True)]
Speaker = Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)]
ParseStatus = Literal["ok", "repaired", "state_rejected", "raw_text"]


def _known_type(value: Any) -> Any:
    """Turn an unknown type into None, so it is inferred from the speaker."""
    cleaned = value.strip().lower() if isinstance(value, str) else None
    return cleaned if cleaned in MESSAGE_TYPES else None


class LlmMessage(LlmModel):
    speaker: Speaker = DM_SPEAKER
    type: Annotated[
        Literal["narration", "character", "dice_check"] | None, BeforeValidator(_known_type)
    ] = None
    action: Text | None = None
    text: Text = ""

    @model_validator(mode="after")
    def _match_type_and_speaker(self) -> LlmMessage:
        """The DM narrates and everyone else is a character."""
        is_dm = self.speaker.casefold() in {"", "dm", "dungeon master"}
        if self.type is None or (self.type == "character" and is_dm):
            self.type = "narration" if is_dm else "character"
        if self.type == "narration" or is_dm:
            self.speaker = DM_SPEAKER
        return self


class ParsedReply(BaseModel):
    status: ParseStatus
    messages: list[LlmMessage]
    changes: StateChanges
