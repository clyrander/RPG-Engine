from __future__ import annotations

from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import AfterValidator, BaseModel, Field, StringConstraints

from app.schemas.common import StrictModel
from app.services import comfyui_workflow

Provider = Literal["openrouter", "custom"]
ImageServer = Literal["openrouter", "custom", "comfyui"]
ImageProvider = Literal["disabled", "openrouter", "custom", "comfyui"]
ImageMode = Literal["manual", "automatic"]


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


def add_api_path(value: str) -> str:
    """Add the /v1 that Ollama and LM Studio need, unless the address has a path already."""
    return f"{value}/v1" if value and not urlsplit(value).path.strip("/") else value


LlmBaseUrl = Annotated[BaseUrl, AfterValidator(add_api_path)]
ModelName = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]
# Empty lets the provider choose, as some models accept no size in pixels.
ImageSize = Annotated[
    str,
    # The pattern is checked before the text is made lowercase.
    StringConstraints(
        strip_whitespace=True,
        to_lower=True,
        pattern=r"^([1-9][0-9]{2,3}[xX][1-9][0-9]{2,3})?$",
    ),
]
PromptText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=4000)]


def _check_workflow(value: str) -> str:
    if value:
        comfyui_workflow.parse(value)
    return value


Workflow = Annotated[
    str,
    StringConstraints(strip_whitespace=True, max_length=200_000),
    AfterValidator(_check_workflow),
]
# Visible ASCII only, because the key is sent in an HTTP header.
ApiKey = Annotated[
    str, StringConstraints(strip_whitespace=True, max_length=512, pattern=r"^[\x21-\x7e]+$")
]


ContextTokens = Annotated[int, Field(ge=2_048, le=10_000_000)]

# What the LLM is asked for. Each use can have generation settings of its own.
GenerationUse = Literal["turn", "plan", "summary", "draft", "image_prompt"]
# Strict, so that true and "1" are not taken for numbers.
Temperature = Annotated[float, Field(strict=True, ge=0, le=2, allow_inf_nan=False)]
TopP = Annotated[float, Field(strict=True, ge=0.01, le=1, allow_inf_nan=False)]
MaxTokens = Annotated[int, Field(strict=True, ge=64, le=200_000)]


class SettingsUpdate(StrictModel):
    """Partial update; read with exclude_unset, so the defaults are never stored.

    An omitted API key is kept and null removes it.
    """

    llm_provider: Provider = "openrouter"
    llm_model: ModelName = ""
    # Null means unknown, and then prompts are not fitted to it.
    context_tokens: ContextTokens | None = None
    correct_replies: bool = True
    # Null leaves the choice to the server, and then nothing is sent.
    turn_temperature: Temperature | None = None
    turn_top_p: TopP | None = None
    turn_max_tokens: MaxTokens | None = None
    plan_temperature: Temperature | None = None
    plan_top_p: TopP | None = None
    plan_max_tokens: MaxTokens | None = None
    summary_temperature: Temperature | None = None
    summary_top_p: TopP | None = None
    summary_max_tokens: MaxTokens | None = None
    draft_temperature: Temperature | None = None
    draft_top_p: TopP | None = None
    draft_max_tokens: MaxTokens | None = None
    image_prompt_temperature: Temperature | None = None
    image_prompt_top_p: TopP | None = None
    image_prompt_max_tokens: MaxTokens | None = None
    prompt_translator_provider: Provider = "openrouter"
    prompt_translator_model: ModelName = ""
    # Empty restores the built-in text, here and for the workflow.
    prompt_translator_instructions: PromptText = ""
    custom_base_url: LlmBaseUrl = ""
    custom_json_mode: bool = False
    image_provider: ImageProvider = "disabled"
    image_mode: ImageMode = "manual"
    image_model: ModelName = ""
    image_size: ImageSize = ""
    image_prompt_prefix: PromptText = ""
    image_negative_prompt: PromptText = ""
    image_base_url: BaseUrl = ""
    comfyui_base_url: BaseUrl = ""
    comfyui_workflow: Workflow = ""
    ollama_unload: bool = False
    openrouter_api_key: ApiKey | None = None
    custom_api_key: ApiKey | None = None
    image_api_key: ApiKey | None = None


class ApiKeyStatus(BaseModel):
    """What the API reveals about a stored key."""

    configured: bool
    last_four: str | None = None


class SettingsOut(BaseModel):
    llm_provider: Provider
    llm_model: str
    # What the server is set to. The app cannot change it; see context_budget.
    context_tokens: int | None
    # Ask once more if a reply contradicts the dice or has invalid state changes.
    correct_replies: bool
    # Sent to the server if set; see settings_service.get_generation().
    turn_temperature: float | None
    turn_top_p: float | None
    turn_max_tokens: int | None
    plan_temperature: float | None
    plan_top_p: float | None
    plan_max_tokens: int | None
    summary_temperature: float | None
    summary_top_p: float | None
    summary_max_tokens: int | None
    draft_temperature: float | None
    draft_top_p: float | None
    draft_max_tokens: int | None
    image_prompt_temperature: float | None
    image_prompt_top_p: float | None
    image_prompt_max_tokens: int | None
    prompt_translator_provider: Provider
    prompt_translator_model: str
    prompt_translator_instructions: str
    custom_base_url: str
    # Ask the custom provider for JSON where the game needs it; see llm_service.chat().
    custom_json_mode: bool
    image_provider: ImageProvider
    image_mode: ImageMode
    image_model: str
    image_size: str
    image_prompt_prefix: str
    image_negative_prompt: str
    image_base_url: str
    comfyui_base_url: str
    comfyui_workflow: str
    # Free the graphics card for a local image server; see llm_service.unload().
    ollama_unload: bool
    openrouter_api_key: ApiKeyStatus
    custom_api_key: ApiKeyStatus
    image_api_key: ApiKeyStatus
    # Everything needed to play a turn is saved. Only a test shows whether it works.
    llm_ready: bool


class ModelList(BaseModel):
    models: list[str]
