from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, model_validator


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
