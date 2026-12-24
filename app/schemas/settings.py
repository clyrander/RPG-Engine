from __future__ import annotations

from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import AfterValidator, BaseModel, StringConstraints

from app.schemas.common import StrictModel

Provider = Literal["openrouter", "custom"]


def _check_base_url(value: str) -> str:
    """Normalise the address. Errors never repeat it: it may hold a password."""
    if not value:
        return ""
    problem = "must look like http://localhost:11434/v1, without a username or query"
    try:
        parts = urlsplit(value)
        parts.port  # noqa: B018 - raises ValueError when invalid
    except ValueError:
        raise ValueError(problem) from None
    if (
        parts.scheme not in {"http", "https"}
        or not parts.hostname
        or "@" in parts.netloc
        or parts.query
        or parts.fragment
        or any(char.isspace() for char in value)
    ):
        raise ValueError(problem)
    return f"{parts.scheme}://{parts.netloc.lower()}{parts.path.rstrip('/')}"


BaseUrl = Annotated[
    str,
    StringConstraints(strip_whitespace=True, max_length=500),
    AfterValidator(_check_base_url),
]
ModelName = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]
# Visible ASCII only, because the key is sent in an HTTP header.
ApiKey = Annotated[
    str, StringConstraints(strip_whitespace=True, max_length=512, pattern=r"^[\x21-\x7e]+$")
]


class SettingsUpdate(StrictModel):
    """Partial update; read with exclude_unset, so the defaults are never stored.

    An omitted API key is kept and null removes it.
    """

    llm_provider: Provider = "openrouter"
    llm_model: ModelName = ""
    prompt_translator_provider: Provider = "openrouter"
    prompt_translator_model: ModelName = ""
    custom_base_url: BaseUrl = ""
    openrouter_api_key: ApiKey | None = None
    custom_api_key: ApiKey | None = None


class ApiKeyStatus(BaseModel):
    """What the API reveals about a stored key."""

    configured: bool
    last_four: str | None = None


class SettingsOut(BaseModel):
    llm_provider: Provider
    llm_model: str
    prompt_translator_provider: Provider
    prompt_translator_model: str
    custom_base_url: str
    openrouter_api_key: ApiKeyStatus
    custom_api_key: ApiKeyStatus


class ModelList(BaseModel):
    models: list[str]
