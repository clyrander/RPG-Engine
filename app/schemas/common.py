from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints, model_validator

ContentRating = Literal["general", "sensitive", "nsfw", "explicit"]
# Only for adults. A file can never turn these on without the player's consent.
MATURE_RATINGS = frozenset({"nsfw", "explicit"})

Name = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)
]
Note = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]


class LlmModel(BaseModel):
    """Part of an LLM reply: unknown fields are ignored and null means not given."""

    @model_validator(mode="before")
    @classmethod
    def _drop_nulls(cls, value: Any) -> Any:
        if isinstance(value, dict):
            return {key: item for key, item in value.items() if item is not None}
        return value


class StrictModel(BaseModel):
    """Request body that rejects unknown fields."""

    model_config = ConfigDict(extra="forbid")
