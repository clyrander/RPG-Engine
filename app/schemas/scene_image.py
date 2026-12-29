from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints, field_validator

from app.schemas.common import LlmModel

# Made by scene_image_service, and never a path. Imported databases are untrusted.
SceneFilename = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}\.(png|jpg|webp)$")]


class SceneSetting(LlmModel):
    place: str = ""
    lighting: str = ""
    mood: str = ""
    background: str = ""


class SceneCharacter(LlmModel):
    # The label the translator was given, such as "woman A".
    id: str = ""
    action: str = ""
    # What they wear in this picture, so that an image model does not take them to be nude.
    clothing: str = ""


class ScenePrompt(LlmModel):
    """A structured reply of the prompt translator, instead of one line of tags."""

    count: str = ""
    rating: str = ""
    scene: SceneSetting = Field(default_factory=SceneSetting)
    characters: list[SceneCharacter]
    # The labels of those listed who are only talked about or are somewhere else.
    absent: list[str] = Field(default_factory=list)

    @field_validator("absent", mode="before")
    @classmethod
    def _labels(cls, value: object) -> list[str]:
        """A small model may write one label, or something else. That must not lose the reply."""
        items = value if isinstance(value, list) else [value]
        return [item for item in items if isinstance(item, str)]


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
    # Only told when the picture has just been made, as it is not stored.
    note: str | None = None
