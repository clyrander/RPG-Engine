"""What scene pictures and portraits share: the image server, the prompt translator and the
queue for the graphics card. Scene pictures are made by image_draft_service.
"""

from __future__ import annotations

import logging
import re
import sqlite3
import threading
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace

from app.errors import ImageError, LlmError
from app.schemas.blueprint import Blueprint
from app.services import (
    campaign_service,
    comfyui_workflow,
    image_cast,
    image_service,
    image_style,
    llm_service,
    settings_service,
)
from app.services.settings_service import ImageConnection, ImageOptions, LlmConnection

logger = logging.getLogger(__name__)

# The turn to draw and the one before it.
STORY_TURNS = 2
MAX_PROMPT = 4_000
QUOTES = "\"'“”"

_fence = re.compile(r"```\w*\n|```")
_negative = re.compile(r"\n[\s*#]*negative prompt\b", re.IGNORECASE)
_label = re.compile(r"[\s*#]*(?:(?:image|positive) )?prompt[\s*]*:[\s*]*", re.IGNORECASE)

# Pictures being made or waiting for it, the first one first. One process, as elsewhere.
_queue: deque[object] = deque()
_queue_changed = threading.Condition()


@contextmanager
def in_turn() -> Iterator[None]:
    """Make one picture at a time, in the order they were asked for.

    Local servers share one graphics card. A plain lock would not keep the order. Reserve the
    picture with scene_image_service.drawing() first, so that it is pending while it waits.
    """
    ticket = object()
    with _queue_changed:
        _queue.append(ticket)
    try:
        with _queue_changed:
            _queue_changed.wait_for(lambda: _queue[0] is ticket)
        yield
    finally:
        with _queue_changed:
            _queue.remove(ticket)
            _queue_changed.notify_all()


def normalize_tags(text: str) -> str:
    """Remove empty and repeated tags, and full stops after them. Weights are kept."""
    tags = (tag.strip().rstrip(". ") for tag in image_cast.split_tags(text))
    # The first of each, whatever its case.
    unique: dict[str, str] = {}
    for tag in filter(None, tags):
        unique.setdefault(tag.casefold(), tag)
    return ", ".join(unique.values())


def clean_prompt(raw: str) -> str:
    """Remove what small models add around the prompt, such as their reasoning, and tidy
    the tags."""
    text = raw.rpartition("</think>")[2].partition("<think>")[0]
    text = _negative.split(_fence.sub("", text), maxsplit=1)[0]
    if label := _label.match(text):
        text = text[label.end() :]
    text = " ".join(text.split())
    if text[:1] in QUOTES and text[-1:] in QUOTES:
        text = text[1:-1].strip()
    return normalize_tags(image_cast.without_crowd(image_cast.sanitize(text)))[:MAX_PROMPT]


@dataclass(frozen=True)
class Painter:
    """Everything needed to make a picture in one campaign."""

    server: ImageConnection
    options: ImageOptions
    translator: LlmConnection
    model: str
    instructions: str
    rating: str
    # Ollama models to remove from memory once the prompt is written.
    unload: tuple[tuple[LlmConnection, str], ...] = ()
    # For the prompt translator.
    generation: dict[str, float | int] = field(default_factory=dict)
    # What a portrait should fit; see image_style.mood().
    mood: str = ""
    # The campaign's own model, until with_model() has looked for it.
    wanted_model: str | None = None
    # For the player, if that model is missing.
    note: str | None = None

    def with_model(self) -> Painter:
        """Use the campaign's own model if ComfyUI has it, or else that in Settings.

        Call before write_prompt(), so that nothing is billed if ComfyUI is not running.
        """
        if self.wanted_model is None:
            return self
        if self.wanted_model in image_service.list_models(self.server):
            return replace(self, options=replace(self.options, model=self.wanted_model))
        note = (
            f'ComfyUI does not have this campaign\'s image model, "{self.wanted_model}", so '
            "the one in Settings was used."
        )
        return replace(self, note=note)

    def with_lora(
        self, lora: image_cast.Lora | None
    ) -> tuple[Painter, image_cast.Lora | None]:
        """The LoRA of a portrait as ComfyUI can load it, or None."""
        if not (
            lora
            and lora.weight
            and self.server.provider == "comfyui"
            and comfyui_workflow.supports_loras(self.options.workflow)
        ):
            return self, None
        try:
            names = image_service.list_loras(self.server)
        except ImageError as exc:
            # Without a list, nothing is known to be missing.
            logger.warning("Could not list ComfyUI's LoRAs: %s", exc)
            return self, None
        if found := image_cast.loadable(lora, names):
            return self, found
        note = (
            f'ComfyUI does not have the LoRA "{lora.name}", so the appearance was used instead.'
        )
        return replace(self, note=" ".join(filter(None, (self.note, note)))), None

    def write_prompt(self, request: list[dict[str, str]]) -> str:
        """The translator's line of tags."""
        # The last message only, as the system prompt is long and the same each time. Only
        # shown with RPG_LOG_LEVEL=DEBUG, as these tell what happens in the story.
        logger.debug("Image translator request=%r", request[-1]["content"])
        try:
            reply = llm_service.chat(
                self.translator, self.model, request, json_mode=False, options=self.generation
            )
            logger.debug("Image translator reply=%r", reply)
            prompt = clean_prompt(reply)
            if not prompt:
                raise LlmError("The LLM sent an empty reply")
        except LlmError as exc:
            # The translator can be another server than the Dungeon Master's.
            raise LlmError(f"The image prompt could not be written. {exc.message}") from exc
        return prompt

    def write_portrait(
        self, request: list[dict[str, str]], look: str, lora: image_cast.Lora | None
    ) -> str:
        """The prompt of a portrait, with the trigger word of its LoRA. The LoRA must come
        from with_lora()."""
        prompt = self.write_prompt(request)
        if lora and lora.trigger:
            anchors = image_cast.with_trigger(lora, look)
            prompt = normalize_tags(f"{anchors}, {prompt}")[:MAX_PROMPT]
        return prompt

    def paint(self, prompt: str, lora: image_cast.Lora | None = None) -> bytes:
        for connection, model in self.unload:
            llm_service.unload(connection, model)
        return image_service.generate_image(self.server, self.options, prompt, lora)


def get_painter(
    conn: sqlite3.Connection,
    slug: str,
    bible: Blueprint | None,
    *,
    portrait: bool = False,
    negative: str | None = None,
) -> Painter:
    """Read the settings, so that anything missing is reported before something is billed."""
    server, options = settings_service.get_image_generator(conn)
    # The player's own for one picture. What the campaign adds is still added.
    if negative is not None:
        options = replace(options, negative_prompt=negative)
    translator, model, instructions = settings_service.get_prompt_translator(conn)
    rating = campaign_service.require_campaign(conn, slug)["content_rating"]
    style, provider = image_style.profile(bible, rating), server.provider
    return Painter(
        server=server,
        options=image_style.apply(options, style, rating, provider=provider, portrait=portrait),
        translator=translator,
        model=model,
        instructions=instructions,
        rating=rating,
        unload=settings_service.get_models_to_unload(conn),
        generation=settings_service.get_generation(conn, "image_prompt"),
        mood=image_style.mood(bible, style),
        wanted_model=image_style.wanted_model(options, style, provider=provider),
    )
