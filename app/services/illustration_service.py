"""Illustrate a turn: turn its text into an image prompt, make the image and store it.

Neither the campaign nor a transaction is held while the servers work, so the player can
go on playing. If the turn is undone meanwhile, storing fails and the image is dropped.
"""

from __future__ import annotations

import logging
import re
import sqlite3
import threading
from collections import deque
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace

from app.config import Settings
from app.db.campaign_db import campaign_db_path
from app.db.connection import open_db
from app.errors import ImageError, LlmError, NotFound
from app.schemas.blueprint import Blueprint
from app.schemas.scene_image import ScenePrompt, TurnImageOut
from app.services import (
    bible_brief,
    bible_service,
    campaign_service,
    comfyui_workflow,
    image_cast,
    image_service,
    image_style,
    llm_parser,
    llm_service,
    prompt_service,
    scene_image_service,
    settings_service,
    state_service,
    turn_service,
    world_service,
)
from app.services.settings_service import ImageConnection, ImageOptions, LlmConnection

logger = logging.getLogger(__name__)

# The turn to draw and the one before it.
STORY_TURNS = 2
MAX_PROMPT = 4_000
# Sent once, after a structured reply that lost people.
RETRY = (
    "You left out {labels}. Reply with the whole JSON object again. Everyone who is still in the "
    "place has an entry in characters, even if the last moment is about someone else. Put the "
    "label of anyone who is not there in absent instead. All other rules still apply."
)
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


def _tidied(regional: image_cast.RegionalPrompt) -> image_cast.RegionalPrompt:
    """Tidy each part by itself, as two people can have the same tag, such as blue eyes."""
    zones = tuple(
        replace(
            zone,
            text=normalize_tags(zone.text)[:MAX_PROMPT],
            detail=normalize_tags(zone.detail)[:MAX_PROMPT],
        )
        for zone in regional.zones
    )
    return image_cast.RegionalPrompt(normalize_tags(regional.base)[:MAX_PROMPT], zones)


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

    def with_loras(
        self, cast: Sequence[image_cast.CastEntry]
    ) -> tuple[Painter, list[image_cast.CastEntry]]:
        """The cast with only the LoRAs that can be loaded. Everyone stays in it, as a
        structured reply is matched to it."""
        wanted = {entry.lora.name for entry in cast if entry.lora and entry.lora.weight}
        names: list[str] | None = None
        if (
            wanted
            and self.server.provider == "comfyui"
            and comfyui_workflow.supports_loras(self.options.workflow)
        ):
            try:
                names = image_service.list_loras(self.server)
            except ImageError as exc:
                logger.warning("Could not list ComfyUI's LoRAs: %s", exc)
        checked = image_cast.with_available(cast, names or ())
        # Without a list, nothing is known to be missing.
        if names is None:
            return self, checked
        found = {name.replace("\\", "/") for name in names}
        missing = sorted(name for name in wanted if name.replace("\\", "/") not in found)
        if not missing:
            return self, checked
        files = ", ".join(f'"{name}"' for name in missing)
        note = f"ComfyUI does not have the LoRA {files}, so the appearance was used instead."
        return replace(self, note=" ".join(filter(None, (self.note, note)))), checked

    def write_prompt(
        self, request: list[dict[str, str]], cast: Sequence[image_cast.CastEntry] = ()
    ) -> str:
        """The translator's line of tags. With a cast, its reply may also be structured."""
        return self.write_scene(request, cast)[0]

    def write_portrait(
        self, request: list[dict[str, str]], cast: Sequence[image_cast.CastEntry]
    ) -> tuple[str, list[image_cast.Lora]]:
        """The prompt and LoRA of a portrait. The cast must come from with_loras()."""
        prompt = self.write_prompt(request)
        loras = [entry.lora for entry in cast if entry.lora]
        looks = [
            image_cast.with_trigger(entry.lora, entry.appearance)
            for entry in cast
            if entry.lora and entry.lora.trigger
        ]
        if looks:
            prompt = normalize_tags(", ".join([*looks, prompt]))[:MAX_PROMPT]
        return prompt, loras

    def write_scene(
        self, request: list[dict[str, str]], cast: Sequence[image_cast.CastEntry] = ()
    ) -> tuple[str, list[image_cast.Lora], image_cast.RegionalPrompt | None, str | None]:
        """The prompt, the LoRAs to load for the trigger words in it, the same prompt in parts
        if two to six people can each have their own part of the picture, and a note for the
        player if people are missing from it.

        The cast must come from with_loras() for any to be loaded.
        """
        regional = note = None
        loras: list[image_cast.Lora] = []
        try:
            reply = self._ask(request)
            scene = llm_parser.parse_scene(reply) if cast else None
            if scene is None:
                prompt = clean_prompt(reply)
            else:
                scene = image_cast.without_talked_of(scene, cast)
                scene, left = self._with_everyone(request, reply, scene, cast)
                if left:
                    note = (
                        f"The prompt translator left {len(left)} of the people in the scene out "
                        "of the picture."
                    )
                scene = image_cast.without_gear(scene, cast)
                told = scene.rating
                scene = image_cast.tone_down(scene)
                if scene.rating != told:
                    logger.debug("Image rating lowered from %r to %r", told, scene.rating)
                characters = image_cast.resolve(scene, cast)
                loras = image_cast.choose_loras(characters)
                loaded = {lora.name for lora in loras}
                line = image_cast.flatten(scene, characters, rating=self.rating, loaded=loaded)
                prompt = normalize_tags(line)[:MAX_PROMPT]
                regional = image_cast.regional(
                    scene, characters, rating=self.rating, loaded=loaded
                )
                if regional:
                    regional = _tidied(regional)
            if note:
                logger.debug("Image note: %s", note)
            if not prompt:
                raise LlmError("The LLM sent an empty reply")
        except LlmError as exc:
            # The translator can be another server than the Dungeon Master's.
            raise LlmError(f"The image prompt could not be written. {exc.message}") from exc
        return prompt, loras, regional, note

    def _ask(self, request: list[dict[str, str]]) -> str:
        # The last message only, as the system prompt is long and the same each time. Only
        # shown with RPG_LOG_LEVEL=DEBUG, as these tell what happens in the story.
        logger.debug("Image translator request=%r", request[-1]["content"])
        reply = llm_service.chat(
            self.translator, self.model, request, json_mode=False, options=self.generation
        )
        logger.debug("Image translator reply=%r", reply)
        return reply

    def _with_everyone(
        self,
        request: list[dict[str, str]],
        reply: str,
        scene: ScenePrompt,
        cast: Sequence[image_cast.CastEntry],
    ) -> tuple[ScenePrompt, list[str]]:
        """Ask once more if a reply lost people. Also returns who is still missing."""
        left = image_cast.left_out(scene, cast)
        if not left:
            return scene, left
        logger.debug("Image cast retry, as the reply left out %s", left)
        again = [
            *request,
            {"role": "assistant", "content": reply},
            {"role": "user", "content": RETRY.format(labels=", ".join(left))},
        ]
        try:
            second = llm_parser.parse_scene(self._ask(again))
        except LlmError as exc:
            # The first reply can still be drawn.
            logger.warning("Could not ask the prompt translator again: %s", exc.message)
            return scene, left
        if second is not None:
            second = image_cast.without_talked_of(second, cast)
        if second is None or len(still := image_cast.left_out(second, cast)) >= len(left):
            logger.debug("Image cast retry was no better, so the first reply is used")
            return scene, left
        logger.debug("Image cast retry is used, still left out: %s", still)
        return second, still

    def paint(
        self,
        prompt: str,
        loras: Sequence[image_cast.Lora] = (),
        regional: image_cast.RegionalPrompt | None = None,
    ) -> bytes:
        for connection, model in self.unload:
            llm_service.unload(connection, model)
        return image_service.generate_image(self.server, self.options, prompt, loras, regional)


def get_painter(
    conn: sqlite3.Connection, slug: str, bible: Blueprint | None, *, portrait: bool = False
) -> Painter:
    """Read the settings, so that anything missing is reported before something is billed."""
    server, options = settings_service.get_image_generator(conn)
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


def illustrate(
    conn: sqlite3.Connection, settings: Settings, slug: str, *, client_turn_id: str
) -> TurnImageOut:
    """Make a new picture of a completed turn. An earlier one is kept until it is saved."""
    path = campaign_db_path(settings, slug)
    with open_db(path) as db:
        bible = bible_service.read(db)
    painter = get_painter(conn, slug, bible)
    with scene_image_service.drawing(slug, client_turn_id), in_turn():
        # Read after the wait, so a turn undone meanwhile costs nothing.
        with open_db(path) as db:
            story = turn_service.completed_until(db, client_turn_id, limit=STORY_TURNS)
            state = state_service.read_state(db)
        if not story:
            raise NotFound("Turn not found")

        painter = painter.with_model()
        looks = None
        if bible is not None:
            looks = bible_brief.looks(
                bible,
                met={npc.name_key for npc in state.npcs},
                places=world_service.place_keys(state.landmarks),
            )
        request, cast = prompt_service.build_image_prompt(
            painter.instructions,
            story,
            state.characters or [],
            rating=painter.rating,
            boundaries=bible_brief.boundaries(bible, picture=True),
            looks=looks,
        )
        painter, cast = painter.with_loras(cast)
        prompt, loras, regional, missing = painter.write_scene(request, cast)
        note = " ".join(filter(None, (painter.note, missing))) or None
        image = scene_image_service.store(
            conn,
            settings,
            slug,
            client_turn_id=client_turn_id,
            data=painter.paint(prompt, loras, regional),
            prompt=prompt,
            model=painter.options.model or None,
        )
    return TurnImageOut(filename=image.filename, prompt=image.prompt, note=note)
