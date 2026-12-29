from __future__ import annotations

import re
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    Field,
    StringConstraints,
    ValidationError,
    field_validator,
    model_validator,
)

from app.schemas.common import LlmModel, StrictModel

# Made by scene_image_service, and never a path. Imported databases are untrusted.
SceneFilename = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}\.(png|jpg|webp)$")]

# Limits of a scene brief. What is longer is cut, as a brief is never worth failing for.
MAX_BRIEF_TEXT = 400
MAX_BRIEF_PEOPLE = 12
_ooc = re.compile(r"[\[(]\s*OOC\b[^\])]*[\])]?", re.IGNORECASE)


def _brief_text(value: Any) -> str:
    """One line without out of character notes, or nothing if it is not text."""
    if not isinstance(value, str):
        return ""
    return " ".join(_ooc.sub("", value).split())[:MAX_BRIEF_TEXT]


BriefText = Annotated[str, BeforeValidator(_brief_text)]


class BriefPerson(LlmModel):
    name: BriefText = ""
    clothing: BriefText = ""
    action: BriefText = ""


class SceneBrief(LlmModel):
    """What can be seen at the end of a turn, as the Dungeon Master tells it."""

    shot_type: BriefText = ""
    setting: BriefText = ""
    lighting: BriefText = ""
    present: list[BriefPerson] = Field(default_factory=list)
    # Only mentioned, or somewhere else.
    absent: list[BriefText] = Field(default_factory=list)

    @field_validator("present", mode="before")
    @classmethod
    def _people(cls, value: object) -> list[object]:
        items = value if isinstance(value, list) else []
        return [item for item in items if isinstance(item, dict | BriefPerson)][
            :MAX_BRIEF_PEOPLE
        ]

    @field_validator("absent", mode="before")
    @classmethod
    def _names(cls, value: object) -> list[object]:
        return value[:MAX_BRIEF_PEOPLE] if isinstance(value, list) else []

    @model_validator(mode="after")
    def _fit_shot(self) -> SceneBrief:
        """The number of people decides where the Dungeon Master's choice does not fit."""
        number = len(self.present)
        shot = self.shot_type.lower()
        if number == 0 or number >= 4 or shot == "establishing":
            shot = "establishing"
        elif number == 3:
            shot = "group"
        elif number == 1 or shot not in ("intimate", "duo"):
            shot = "duo" if number == 2 else "intimate"
        self.shot_type = shot
        return self


def read_brief(value: object) -> SceneBrief | None:
    """A brief from an LLM's reply, or None if it says nothing that can be drawn."""
    try:
        brief = SceneBrief.model_validate(value)
    except ValidationError:
        return None
    return brief if brief.setting or brief.present else None


class SceneImage(BaseModel):
    """The picture of a turn, as stored. The file is in the campaign's assets folder."""

    turn_id: int
    filename: SceneFilename
    prompt: Annotated[str, StringConstraints(max_length=10_000)]
    model: Annotated[str, StringConstraints(max_length=200)] | None
    created_at: Annotated[str, StringConstraints(max_length=40)]


class TurnImageOut(BaseModel):
    """The picture shown with a turn. The prompt describes it, without the prefix."""

    filename: str
    prompt: str


# As much as an image prompt can be, also when the player edits it.
MAX_DRAFT_PROMPT = 4_000
DraftText = Annotated[
    str, StringConstraints(strip_whitespace=True, max_length=MAX_DRAFT_PROMPT)
]


class ImageDraft(BaseModel):
    """An image prompt for the player to review, as stored."""

    turn_id: int
    client_turn_id: str
    status: Literal["draft", "queued"]
    positive_prompt: DraftText
    negative_prompt: DraftText
    # How many are physically there, for a warning that they may blend.
    people: Annotated[int, Field(ge=0, le=MAX_BRIEF_PEOPLE)]
    # Drawn as a view of the place, without anyone in particular.
    atmosphere: bool
    note: Annotated[str, StringConstraints(max_length=1_000)] | None
    created_at: Annotated[str, StringConstraints(max_length=40)]


class DraftRequest(StrictModel):
    generalize: bool = False
    # Asked for by the page after a turn, not by the player.
    automatic: bool = False


class DraftEdit(StrictModel):
    """What is left out is kept."""

    positive_prompt: DraftText | None = None
    negative_prompt: DraftText | None = None


class DraftQueue(StrictModel):
    client_turn_ids: list[str] = Field(min_length=1, max_length=100)
