"""The reply we ask the LLM for, after parsing."""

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

from app.schemas.character import Ability
from app.schemas.common import LlmModel, Name
from app.schemas.dice import Dice
from app.schemas.notebook import NotebookUpdate
from app.schemas.scene_image import SceneBrief
from app.schemas.state import StateChanges
from app.services.names import name_key
from app.services.rules_engine import SKILLS, RollMode

DM_SPEAKER = "DM"
MESSAGE_TYPES = ("narration", "character", "dice_check")
UNREADABLE_CHECK = "A check that could not be calculated"

Text = Annotated[str, StringConstraints(strip_whitespace=True)]
Speaker = Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)]
ParseStatus = Literal["ok", "repaired", "state_rejected", "raw_text"]


def _known_type(value: Any) -> Any:
    """Turn an unknown type into None, so it is inferred from the speaker."""
    cleaned = value.strip().lower() if isinstance(value, str) else None
    return cleaned if cleaned in MESSAGE_TYPES else None


def _short_ability(value: Any) -> Any:
    """Accept Dexterity and dex as DEX."""
    return value.strip()[:3].upper() if isinstance(value, str) else value


def _known_skill(value: Any) -> str:
    key = name_key(value) if isinstance(value, str) else None
    for skill in SKILLS:
        if name_key(skill) == key:
            return skill
    raise ValueError("Unknown skill")


class DiceCheck(LlmModel):
    """A check the app calculates from the character's sheet."""

    character: Name
    type: Literal["skill", "ability", "save", "attack", "spell_attack"]
    skill: Annotated[str, BeforeValidator(_known_skill)] | None = None
    ability: Annotated[Ability, BeforeValidator(_short_ability)] | None = None
    # The armor class for attacks.
    dc: Annotated[int, Field(ge=0, le=99)]
    mode: RollMode = "normal"
    # What the story says happened.
    success: bool | None = None

    @model_validator(mode="after")
    def _check_complete(self) -> DiceCheck:
        if self.type == "skill" and self.skill is None:
            raise ValueError("A skill check needs a skill")
        if self.type in ("ability", "save") and self.ability is None:
            raise ValueError("This check needs an ability")
        return self


def _valid_check(value: Any) -> DiceCheck | None:
    """Turn a bad check into None, so the message's own text is shown instead."""
    try:
        return DiceCheck.model_validate(value)
    except ValidationError:
        return None


class LlmMessage(LlmModel):
    speaker: Speaker = DM_SPEAKER
    type: Annotated[
        Literal["narration", "character", "dice_check"] | None, BeforeValidator(_known_type)
    ] = None
    action: Text | None = None
    text: Text = ""
    check: Annotated[DiceCheck | None, BeforeValidator(_valid_check)] = None

    @model_validator(mode="after")
    def _match_type_and_speaker(self) -> LlmMessage:
        """The DM narrates and everyone else is a character."""
        if self.type is None and self.check:
            self.type = "dice_check"
        if self.type == "dice_check":
            # Without a text it would be left out, and later checks would get its roll.
            if self.check is None and "check" in self.model_fields_set and not self.text:
                self.text = UNREADABLE_CHECK
        else:
            self.check = None
        is_dm = self.speaker.casefold() in {"", "dm", "dungeon master"}
        if self.type is None or (self.type == "character" and is_dm):
            self.type = "narration" if is_dm else "character"
        if self.type == "narration" or is_dm:
            self.speaker = DM_SPEAKER
        return self


class AppMessage(LlmMessage):
    """A result worked out by the app. Its dice are never read from the LLM's reply."""

    type: Literal["dice_check"] = "dice_check"
    dice: list[Dice] = Field(default_factory=list)


class ParsedReply(BaseModel):
    # None if no LLM was asked.
    status: ParseStatus | None
    messages: list[LlmMessage]
    changes: StateChanges
    # Why the state changes were rejected, for the LLM only.
    problems: list[str] = Field(default_factory=list)
    notebook: NotebookUpdate = Field(default_factory=NotebookUpdate)
    # For pictures. None if it was not asked for or could not be read.
    brief: SceneBrief | None = None
