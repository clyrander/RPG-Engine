"""Illustrate a turn: turn its text into an image prompt, make the image and store it.

Neither the campaign nor a transaction is held while the servers work, so the player can
go on playing. If the turn is undone meanwhile, storing fails and the image is dropped.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field, replace

from app.config import Settings
from app.db.campaign_db import campaign_db_path
from app.db.connection import open_db
from app.errors import LlmError, NotFound
from app.schemas.scene_image import TurnImageOut
from app.services import (
    bible_brief,
    bible_service,
    campaign_service,
    character_service,
    image_service,
    llm_service,
    prompt_service,
    scene_image_service,
    settings_service,
    turn_service,
)
from app.services.settings_service import ImageConnection, ImageOptions, LlmConnection

# The turn to draw and the one before it.
STORY_TURNS = 2
MAX_PROMPT = 4_000
QUOTES = "\"'“”"

_fence = re.compile(r"```\w*\n|```")
_negative = re.compile(r"\n[\s*#]*negative prompt\b", re.IGNORECASE)
_label = re.compile(r"[\s*#]*(?:(?:image|positive) )?prompt[\s*]*:[\s*]*", re.IGNORECASE)


def clean_prompt(raw: str) -> str:
    """Remove what small models add around the prompt, such as their reasoning."""
    text = raw.rpartition("</think>")[2].partition("<think>")[0]
    text = _negative.split(_fence.sub("", text), maxsplit=1)[0]
    if label := _label.match(text):
        text = text[label.end() :]
    text = " ".join(text.split())
    if text[:1] in QUOTES and text[-1:] in QUOTES:
        text = text[1:-1].strip()
    return text[:MAX_PROMPT]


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

    def write_prompt(self, request: list[dict[str, str]]) -> str:
        try:
            prompt = clean_prompt(
                llm_service.chat(
                    self.translator,
                    self.model,
                    request,
                    json_mode=False,
                    options=self.generation,
                )
            )
            if not prompt:
                raise LlmError("The LLM sent an empty reply")
        except LlmError as exc:
            # The translator can be another server than the Dungeon Master's.
            raise LlmError(f"The image prompt could not be written. {exc.message}") from exc
        return prompt

    def paint(self, prompt: str) -> bytes:
        for connection, model in self.unload:
            llm_service.unload(connection, model)
        return image_service.generate_image(self.server, self.options, prompt)


def get_painter(conn: sqlite3.Connection, slug: str, *, square: str | None = None) -> Painter:
    """Read the settings, so that anything missing is reported before something is billed.

    square is a size to use instead of the one for scenes, where the server takes sizes.
    """
    server, options = settings_service.get_image_generator(conn)
    translator, model, instructions = settings_service.get_prompt_translator(conn)
    rating = campaign_service.require_campaign(conn, slug)["content_rating"]
    terms = [options.negative_prompt, prompt_service.UNWANTED_IMAGE_TERMS[rating]]
    options = replace(options, negative_prompt=", ".join(filter(None, terms)))
    if square and (options.size or server.provider == "comfyui"):
        options = replace(options, size=square)
    unload = settings_service.get_models_to_unload(conn)
    generation = settings_service.get_generation(conn, "image_prompt")
    return Painter(server, options, translator, model, instructions, rating, unload, generation)


def illustrate(
    conn: sqlite3.Connection, settings: Settings, slug: str, *, client_turn_id: str
) -> TurnImageOut:
    """Make a new picture of a completed turn. An earlier one is kept until it is saved."""
    painter = get_painter(conn, slug)
    with scene_image_service.drawing(slug, client_turn_id):
        with open_db(campaign_db_path(settings, slug)) as db:
            story = turn_service.completed_until(db, client_turn_id, limit=STORY_TURNS)
            characters = character_service.read_all(db)
            boundaries = bible_brief.boundaries(bible_service.read(db), picture=True)
        if not story:
            raise NotFound("Turn not found")

        request = prompt_service.build_image_prompt(
            painter.instructions,
            story,
            characters,
            rating=painter.rating,
            boundaries=boundaries,
        )
        prompt = painter.write_prompt(request)
        image = scene_image_service.store(
            conn,
            settings,
            slug,
            client_turn_id=client_turn_id,
            data=painter.paint(prompt),
            prompt=prompt,
            model=painter.options.model or None,
        )
    return TurnImageOut(filename=image.filename, prompt=image.prompt)
