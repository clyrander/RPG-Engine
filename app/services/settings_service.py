"""LLM and image settings in global.db. API keys never leave this module unmasked,
except in the connections made for the LLM and image clients."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field, replace
from typing import Any, get_args
from urllib.parse import urlsplit

from app.db import global_db
from app.db.connection import transaction
from app.errors import Conflict
from app.schemas.settings import (
    ApiKeyStatus,
    GenerationUse,
    ImageServer,
    Provider,
    SettingsOut,
    add_api_path,
)
from app.services import comfyui_workflow

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
TRANSLATOR_INSTRUCTIONS = """\
You write prompts for an image generator that is trained on Danbooru tags. Turn the scene you
are given into one prompt that shows its most striking moment as a single picture.

- Reply with one single line of short tags in English, separated by commas. Never write
  sentences, line breaks, quotes, headings or explanations.
- Start with how many people are seen: 1girl, 1boy, or for more 2girls or 1boy, 1girl. Count
  a woman, girl or female as girl, and a man, boy or male as boy. Use 1other if nothing tells.
  These tags only count people and say nothing of their age.
- Right after the count, write one rating tag for what is visible in this picture, not for its
  mood: rating:general for ordinary scenes, also drinking in a tavern, rating:sensitive for
  flirting, a corset, a low neckline, a clothed kiss, embrace or romantic tension,
  rating:questionable only for clearly suggestive poses, partly undressed people or bathing,
  and rating:explicit only for visible nudity or sexual acts.
- The content rating and limits below come first. If the content rating is general or
  sensitive, or if anyone seen is or looks under 18 or has an unclear age, always write
  rating:general and show everyone clothed.
- For portraits, always use rating:general.
- Then, in this order: what they do and their position, their body, what they wear now, the
  place, the light.
- Never write names of people or places, or labels such as person A. Describe what they
  look like instead.
- Always keep the physical features and age you are given, as English tags: hair, eyes, skin,
  build, stubble, scars.
- Clothes, armor and weapons in an appearance, such as those after "Usually wears:", are only
  what someone usually has. Add them only if they fit the scene, and never write that label.
  In bed or bath scenes, leave out outerwear, armor and weapons unless the text mentions them.
- Always say what everyone seen wears now, such as clothed, linen shirt. Write shirtless,
  partially clothed or nude only if the text says so, never because a scene is romantic or
  intense.
- Translate every word that is not English. Use common words for what is seen instead of
  invented or rare ones, such as wool skirt for yllekjol.
- Only literal, concrete visual tags. Never use metaphors, idioms, or ambiguous verbs such as
  driving, riding a wave, exploding, matching rhythm, or losing control. Describe the exact
  physical pose or action instead.
- Only what can be seen. Leave out sounds, smells, feelings, thoughts, speech and game rules.
- If there is a crowd or people in the background, do not count them. Say briefly what they
  wear to fit the place, such as clothed patrons in a tavern. Only in a busy public place,
  vary them, such as diverse crowd, varied hair colors, varied skin tones or varied species.
  Never add a crowd to an empty, closed or secret place. Write scantily clad only for adults,
  and only if the rating rules above allow it.
- Only for a portrait, keep the usual clothes and gear, and always include the light you are
  asked for and a fitting environment behind the character, never a plain or studio
  background. In all other pictures, the place and the light come from the scene.

Example: 1boy, 1girl, rating:general, walking, holding lantern, red hair, wool skirt, \
stone quay, fog, moonlight
Example: 1boy, rating:questionable, lying in bed, black hair, stubble, muscular, \
40 years old, shirtless, blanket, inn room, candlelight"""
# Used unless the player has chosen another. Tags need obedience rather than variety.
IMAGE_PROMPT_TEMPERATURE = 0.2
# Named as in the API of the LLM server. The settings have the use before the name.
GENERATION_OPTIONS = ("temperature", "top_p", "max_tokens")
DEFAULTS = {
    "llm_provider": "openrouter",
    "llm_model": "",
    "context_tokens": None,
    "correct_replies": True,
    **{f"{use}_{name}": None for use in get_args(GenerationUse) for name in GENERATION_OPTIONS},
    "prompt_translator_provider": "openrouter",
    "prompt_translator_model": "",
    "prompt_translator_instructions": TRANSLATOR_INSTRUCTIONS,
    "custom_base_url": "",
    "custom_json_mode": False,
    "image_provider": "disabled",
    "image_mode": "manual",
    "image_model": "",
    "image_size": "",
    "image_prompt_prefix": "",
    "image_negative_prompt": (
        "worst quality, low quality, blurry, extra fingers, deformed hands, text, watermark"
    ),
    "image_base_url": "",
    "comfyui_base_url": "",
    "comfyui_workflow": comfyui_workflow.DEFAULT_WORKFLOW,
    "ollama_unload": False,
}
# Not stored while they are empty or unchanged, so a better default reaches everyone.
BUILT_IN_TEXTS = ("prompt_translator_instructions", "comfyui_workflow")
# Each key belongs to the server at this address.
KEY_ADDRESSES = {"custom_api_key": "custom_base_url", "image_api_key": "image_base_url"}
# Shorter keys are not hinted at: four characters would be too much of them.
MIN_LENGTH_FOR_HINT = 12


@dataclass(frozen=True)
class LlmConnection:
    provider: Provider
    base_url: str
    api_key: str | None = field(repr=False)
    # Whether a custom server is asked for JSON. OpenRouter always is.
    json_mode: bool = False
    # Tokens the Dungeon Master's model has room for. None if the player has not said.
    context: int | None = None


@dataclass(frozen=True)
class ImageConnection:
    provider: ImageServer
    base_url: str
    api_key: str | None = field(repr=False)


@dataclass(frozen=True)
class ImageOptions:
    """How to make images. Only ComfyUI uses the negative prompt and what follows it."""

    model: str
    size: str
    prompt_prefix: str
    negative_prompt: str
    workflow: dict[str, Any] = field(repr=False)
    # Not settings, but a campaign can have its own; see image_style.
    steps: int = 28
    cfg: float = 6


def _mask(key: str | None) -> ApiKeyStatus:
    if not key:
        return ApiKeyStatus(configured=False)
    hint = key[-4:] if len(key) >= MIN_LENGTH_FOR_HINT else None
    return ApiKeyStatus(configured=True, last_four=hint)


def _server(url: str) -> tuple[str, str | None, int | None]:
    parts = urlsplit(url)
    port = parts.port or {"http": 80, "https": 443}.get(parts.scheme)
    return parts.scheme, parts.hostname, port


def read(conn: sqlite3.Connection) -> SettingsOut:
    stored = global_db.read_settings(conn)
    return SettingsOut(
        **{name: stored.get(name, default) for name, default in DEFAULTS.items()},
        openrouter_api_key=_mask(stored.get("openrouter_api_key")),
        custom_api_key=_mask(stored.get("custom_api_key")),
        image_api_key=_mask(stored.get("image_api_key")),
        llm_ready=_llm_ready(stored),
    )


def update(
    conn: sqlite3.Connection, changes: dict[str, str | bool | int | float | None]
) -> SettingsOut:
    changes = {
        name: None if name in BUILT_IN_TEXTS and value in ("", DEFAULTS[name]) else value
        for name, value in changes.items()
    }
    with transaction(conn):
        stored = global_db.read_settings(conn)
        for key, address in KEY_ADDRESSES.items():
            old_url = stored.get(address, "")
            new_url = changes.get(address, old_url) or ""
            # Never send a key saved for one server to another.
            if old_url and _server(old_url) != _server(new_url):
                changes = {key: None, **changes}
        global_db.write_settings(conn, changes)
    return read(conn)


def get_connection(conn: sqlite3.Connection, provider: Provider) -> LlmConnection:
    return _connection(global_db.read_settings(conn), provider)


def _connection(stored: dict[str, str], provider: Provider) -> LlmConnection:
    if provider == "openrouter":
        base_url = OPENROUTER_BASE_URL
    else:
        base_url = stored.get("custom_base_url", "")
        if not base_url:
            raise Conflict("Save the address of the custom provider in Settings first")
        # Addresses saved by early versions may lack it.
        base_url = add_api_path(base_url)
    return LlmConnection(
        provider,
        base_url,
        stored.get(f"{provider}_api_key"),
        json_mode=provider == "custom" and stored.get("custom_json_mode") == "1",
    )


def _require_openrouter_key(connection: LlmConnection | ImageConnection) -> None:
    if connection.provider == "openrouter" and not connection.api_key:
        raise Conflict("Save your OpenRouter API key in Settings first")


def get_dungeon_master(conn: sqlite3.Connection) -> tuple[LlmConnection, str]:
    """The connection and model that play the DM, or an error saying what is missing."""
    return _dungeon_master(global_db.read_settings(conn))


def _dungeon_master(stored: dict[str, str]) -> tuple[LlmConnection, str]:
    model = stored.get("llm_model", DEFAULTS["llm_model"])
    if not model:
        raise Conflict("Choose a Dungeon Master model in Settings first")
    connection = _connection(stored, stored.get("llm_provider", DEFAULTS["llm_provider"]))
    _require_openrouter_key(connection)
    context = stored.get("context_tokens")
    return replace(connection, context=int(context) if context else None), model


def _llm_ready(stored: dict[str, str]) -> bool:
    """Whether everything needed to play a turn is saved. It may still not work."""
    try:
        _dungeon_master(stored)
    except Conflict:
        return False
    return True


def get_prompt_translator(conn: sqlite3.Connection) -> tuple[LlmConnection, str, str]:
    """The connection, model and instructions that turn a scene into an image prompt.

    Without a model of its own, the Dungeon Master's provider and model are used.
    """
    settings = read(conn)
    instructions = settings.prompt_translator_instructions
    if not settings.prompt_translator_model:
        return *get_dungeon_master(conn), instructions
    connection = get_connection(conn, settings.prompt_translator_provider)
    _require_openrouter_key(connection)
    return connection, settings.prompt_translator_model, instructions


def get_generation(conn: sqlite3.Connection, use: GenerationUse) -> dict[str, float | int]:
    """The generation settings for one use, by their names in the API: what the player has
    chosen, and otherwise only a low temperature for image prompts."""
    settings = read(conn)
    values = {name: getattr(settings, f"{use}_{name}") for name in GENERATION_OPTIONS}
    if use == "image_prompt" and values["temperature"] is None:
        values["temperature"] = IMAGE_PROMPT_TEMPERATURE
    # Zero is a choice too.
    return {name: value for name, value in values.items() if value is not None}


def get_models_to_unload(conn: sqlite3.Connection) -> tuple[tuple[LlmConnection, str], ...]:
    """The Ollama models to remove from memory before a local server makes a picture."""
    settings = read(conn)
    is_local = settings.image_provider in ("comfyui", "custom")
    if not (settings.ollama_unload and is_local and settings.custom_base_url):
        return ()
    connection = get_connection(conn, "custom")
    roles = (
        (settings.llm_provider, settings.llm_model),
        (settings.prompt_translator_provider, settings.prompt_translator_model),
    )
    # Once each, as both roles may use the same model. One that is not chosen is empty.
    models = dict.fromkeys(model for provider, model in roles if provider == "custom" and model)
    return tuple((connection, model) for model in models)


def get_image_connection(conn: sqlite3.Connection, provider: ImageServer) -> ImageConnection:
    stored = global_db.read_settings(conn)
    if provider == "openrouter":
        key = stored.get("openrouter_api_key")
        return ImageConnection(provider, OPENROUTER_BASE_URL, key)
    if provider == "comfyui":
        base_url, key, name = stored.get("comfyui_base_url", ""), None, "ComfyUI"
    else:
        base_url, key = stored.get("image_base_url", ""), stored.get("image_api_key")
        name = "the image server"
    if not base_url:
        raise Conflict(f"Save the address of {name} in Settings first")
    return ImageConnection(provider, base_url, key)


def get_image_generator(conn: sqlite3.Connection) -> tuple[ImageConnection, ImageOptions]:
    """Everything needed to make images, or an error saying what is missing."""
    settings = read(conn)
    if settings.image_provider == "disabled":
        raise Conflict("Choose an image provider in Settings first")
    connection = get_image_connection(conn, settings.image_provider)
    _require_openrouter_key(connection)
    # A workflow of the player's own may name its model itself.
    needs_model = connection.provider != "comfyui" or comfyui_workflow.uses(
        settings.comfyui_workflow, "model"
    )
    if needs_model and not settings.image_model:
        raise Conflict("Choose an image model in Settings first")
    return connection, ImageOptions(
        model=settings.image_model,
        size=settings.image_size,
        prompt_prefix=settings.image_prompt_prefix,
        negative_prompt=settings.image_negative_prompt,
        workflow=comfyui_workflow.parse(settings.comfyui_workflow),
    )
