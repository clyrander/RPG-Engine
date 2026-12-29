"""Image drafts: write a prompt from a turn's scene brief, let the player review it, and
paint the approved ones.

As in illustration_service, neither the campaign nor a transaction is held while the servers
work. Scene pictures use no LoRAs and no regional prompts.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Iterable, Sequence
from pathlib import Path

from pydantic import ValidationError

from app.config import Settings
from app.db.campaign_db import DB_FILENAME, campaign_db_path
from app.db.connection import open_db, transaction, utc_now
from app.errors import AppError, Conflict, ImageInProgress, LlmError, NotFound
from app.schemas.scene_image import (
    MAX_DRAFT_PROMPT,
    DraftEdit,
    ImageDraft,
    SceneBrief,
    read_brief,
)
from app.services import (
    bible_brief,
    bible_service,
    campaign_service,
    illustration_service,
    llm_parser,
    llm_service,
    prompt_service,
    scene_image_service,
    settings_service,
    state_service,
    turn_service,
    world_service,
)

logger = logging.getLogger(__name__)

NO_BRIEF = "The Dungeon Master could not describe this scene, so write the prompt yourself"
NO_TRANSLATION = "The prompt translator failed, so this is the scene as it was described"
INTERRUPTED = "Painting was interrupted. Queue it again if there is no picture"
UNEXPECTED = "Something went wrong while painting; see the server log"

_SELECT = """
    SELECT image_drafts.*, turns.client_turn_id
    FROM image_drafts JOIN turns ON turns.id = image_drafts.turn_id
"""


def _read(db: sqlite3.Connection, client_turn_id: str) -> ImageDraft | None:
    row = db.execute(f"{_SELECT} WHERE client_turn_id = ?", (client_turn_id,)).fetchone()
    return ImageDraft(**dict(row)) if row else None


def _require(db: sqlite3.Connection, client_turn_id: str) -> ImageDraft:
    draft = _read(db, client_turn_id)
    if draft is None:
        raise NotFound("There is no draft for this turn")
    return draft


def _require_waiting_for_review(draft: ImageDraft | None) -> None:
    if draft is not None and draft.status == "queued":
        raise ImageInProgress("This picture is queued. Discard it first to change it")


def list_drafts(settings: Settings, slug: str) -> list[ImageDraft]:
    """Drafts and queued ones, oldest turn first."""
    with open_db(campaign_db_path(settings, slug)) as db:
        rows = db.execute(f"{_SELECT} ORDER BY turn_id").fetchall()
    return [ImageDraft(**dict(row)) for row in rows]


# --- Writing -----------------------------------------------------------------


def _saved_brief(db: sqlite3.Connection, turn_id: int) -> SceneBrief | None:
    row = db.execute("SELECT scene_brief FROM turns WHERE id = ?", (turn_id,)).fetchone()
    # It can come from an imported campaign.
    return read_brief(llm_parser.load_json(row["scene_brief"])) if row else None


def _ask_for_brief(
    conn: sqlite3.Connection, request: list[dict[str, str]]
) -> SceneBrief | None:
    """Ask the Dungeon Master once. None if that fails or is refused."""
    connection, model = settings_service.get_dungeon_master(conn)
    options = settings_service.get_generation(conn, "turn")
    try:
        reply = llm_service.chat(connection, model, request, options=options)
    except LlmError as exc:
        logger.warning("Could not get a scene brief: %s", exc.message)
        return None
    logger.debug("Scene brief reply=%r", reply)
    return llm_parser.parse_brief(reply)


def _story_texts(db: sqlite3.Connection, turn_id: int) -> list[str]:
    rows = db.execute(
        "SELECT text FROM messages WHERE turn_id = ? ORDER BY position", (turn_id,)
    )
    return [row["text"] for row in rows]


def create(
    conn: sqlite3.Connection,
    settings: Settings,
    slug: str,
    *,
    client_turn_id: str,
    generalize: bool = False,
    automatic: bool = False,
) -> ImageDraft | None:
    """Write a new draft for a completed turn, replacing an earlier one. Nothing is painted.

    A turn without a brief gets one here, and only when the player asks. An automatic
    request for such a turn does nothing.
    """
    path = campaign_db_path(settings, slug)
    with open_db(path) as db:
        bible = bible_service.read(db)
    # Read first, so that missing settings are reported before anything is billed.
    painter = illustration_service.get_painter(conn, slug, bible)
    negative = settings_service.read(conn).image_negative_prompt
    with scene_image_service.drawing(slug, client_turn_id), illustration_service.in_turn():
        with open_db(path) as db:
            _require_waiting_for_review(_read(db, client_turn_id))
            story = turn_service.completed_until(
                db, client_turn_id, limit=illustration_service.STORY_TURNS
            )
            if not story:
                raise NotFound("Turn not found")
            texts = _story_texts(db, story[-1].id)
            brief = _saved_brief(db, story[-1].id)
            state = state_service.read_state(db)

        boundaries = bible_brief.boundaries(bible, picture=True)
        backfilled = None
        if brief is None and automatic:
            return None
        if brief is None:
            request = prompt_service.build_backfill_prompt(
                story, state.characters or [], rating=painter.rating, boundaries=boundaries
            )
            brief = backfilled = _ask_for_brief(conn, request)

        positive, note = "", NO_BRIEF
        atmosphere, people = generalize, 0
        if brief is not None:
            looks = None
            if bible is not None:
                looks = bible_brief.looks(
                    bible,
                    met={npc.name_key for npc in state.npcs},
                    places=world_service.place_keys(state.landmarks),
                )
            atmosphere = generalize or brief.shot_type == "establishing"
            people = len(brief.present)
            request, plain = prompt_service.build_draft_prompt(
                painter.instructions,
                brief,
                state.characters or [],
                rating=painter.rating,
                boundaries=boundaries,
                looks=looks,
                atmosphere=atmosphere,
            )
            try:
                positive, note = painter.write_prompt(request), None
            except LlmError as exc:
                logger.warning("Could not write an image prompt: %s", exc.message)
                positive, note = illustration_service.normalize_tags(plain), NO_TRANSLATION

        with campaign_service.editing(conn, settings, slug) as db:
            turn = db.execute(
                "SELECT id FROM turns WHERE client_turn_id = ? AND status = 'complete'",
                (client_turn_id,),
            ).fetchone()
            if turn is None:
                raise NotFound("Turn not found")
            if _story_texts(db, turn["id"]) != texts:
                note = turn_service.STALE_DRAFT
            elif backfilled is not None:
                db.execute(
                    "UPDATE turns SET scene_brief = ? WHERE id = ?",
                    (backfilled.model_dump_json(), turn["id"]),
                )
            values = (turn["id"], positive[:MAX_DRAFT_PROMPT], negative[:MAX_DRAFT_PROMPT])
            db.execute(
                """
                INSERT OR REPLACE INTO image_drafts
                    (turn_id, status, positive_prompt, negative_prompt, people, atmosphere,
                     note, created_at)
                VALUES (?, 'draft', ?, ?, ?, ?, ?, ?)
                """,
                (*values, people, atmosphere, note, utc_now()),
            )
            return _require(db, client_turn_id)


# --- Reviewing ---------------------------------------------------------------


def edit(
    conn: sqlite3.Connection,
    settings: Settings,
    slug: str,
    *,
    client_turn_id: str,
    changes: DraftEdit,
) -> ImageDraft:
    """The player's own words are stored as they are."""
    with campaign_service.editing(conn, settings, slug) as db:
        draft = _require(db, client_turn_id)
        _require_waiting_for_review(draft)
        new = draft.model_copy(update=changes.model_dump(exclude_none=True))
        db.execute(
            "UPDATE image_drafts SET positive_prompt = ?, negative_prompt = ? "
            "WHERE turn_id = ?",
            (new.positive_prompt, new.negative_prompt, new.turn_id),
        )
        return new


def discard(
    conn: sqlite3.Connection, settings: Settings, slug: str, *, client_turn_id: str
) -> None:
    """Also cancels a queued one. If it is being painted, the picture is dropped."""
    with campaign_service.editing(conn, settings, slug) as db:
        draft = _require(db, client_turn_id)
        db.execute("DELETE FROM image_drafts WHERE turn_id = ?", (draft.turn_id,))


def queue(
    conn: sqlite3.Connection, settings: Settings, slug: str, client_turn_ids: Sequence[str]
) -> list[ImageDraft]:
    """Approve drafts, all or none. Returns those to give to paint()."""
    with open_db(campaign_db_path(settings, slug)) as db:
        bible = bible_service.read(db)
    # Missing settings are reported now, not by the painting.
    illustration_service.get_painter(conn, slug, bible)
    drawn = scene_image_service.turns_being_drawn(slug)
    queued = []
    with campaign_service.editing(conn, settings, slug) as db:
        for client_turn_id in dict.fromkeys(client_turn_ids):
            draft = _require(db, client_turn_id)
            if draft.status == "queued":
                continue
            if client_turn_id in drawn:
                raise ImageInProgress("A picture of one of these turns is already being made")
            if not draft.positive_prompt:
                raise Conflict("Write a prompt for every picture first")
            db.execute(
                "UPDATE image_drafts SET status = 'queued', note = NULL WHERE turn_id = ?",
                (draft.turn_id,),
            )
            queued.append(_require(db, client_turn_id))
    return queued


# --- Painting ----------------------------------------------------------------


def _give_back(
    conn: sqlite3.Connection, settings: Settings, slug: str, job: ImageDraft, note: str
) -> None:
    """Return a draft to review after painting it failed, unless it was changed meanwhile."""
    try:
        with campaign_service.editing(conn, settings, slug) as db:
            db.execute(
                "UPDATE image_drafts SET status = 'draft', note = ? "
                "WHERE turn_id = ? AND status = 'queued' AND created_at = ?",
                (note, job.turn_id, job.created_at),
            )
    except (AppError, OSError, sqlite3.Error) as exc:
        # The next startup returns it.
        logger.warning("Could not return a draft in %s: %s", slug, exc)


def _paint_one(
    conn: sqlite3.Connection, settings: Settings, slug: str, job: ImageDraft
) -> None:
    path = campaign_db_path(settings, slug)
    with scene_image_service.drawing(slug, job.client_turn_id):
        # Read after the wait, so one discarded or changed meanwhile costs nothing.
        with open_db(path) as db:
            draft = _read(db, job.client_turn_id)
            bible = bible_service.read(db)
        if draft is None or draft.status != "queued" or draft.created_at != job.created_at:
            return
        painter = illustration_service.get_painter(
            conn, slug, bible, negative=draft.negative_prompt
        ).with_model()
        if painter.note:
            logger.warning("%s: %s", slug, painter.note)
        scene_image_service.store(
            conn,
            settings,
            slug,
            client_turn_id=draft.client_turn_id,
            data=painter.paint(draft.positive_prompt),
            prompt=draft.positive_prompt,
            model=painter.options.model or None,
            draft=draft.created_at,
        )


def paint(settings: Settings, slug: str, jobs: Sequence[ImageDraft]) -> None:
    """Paint queued drafts one at a time. Runs in the background and never raises.

    A failed one goes back to review and is not tried again, as it may have been billed.
    """
    for job in jobs:
        try:
            # A connection of its own, as the request's is closed by now.
            with illustration_service.in_turn(), open_db(settings.global_db_path) as conn:
                try:
                    _paint_one(conn, settings, slug, job)
                except AppError as exc:
                    logger.warning("Could not paint a picture in %s: %s", slug, exc.message)
                    _give_back(conn, settings, slug, job, exc.message)
                except Exception:
                    logger.exception("Could not paint a picture in %s", slug)
                    _give_back(conn, settings, slug, job, UNEXPECTED)
        except Exception:
            logger.exception("Could not paint a picture in %s", slug)


# --- Startup and import ------------------------------------------------------


def _release(db: sqlite3.Connection) -> None:
    db.execute(
        "UPDATE image_drafts SET status = 'draft', note = ? WHERE status = 'queued'",
        (INTERRUPTED,),
    )


def release_all(settings: Settings, slugs: Iterable[str]) -> None:
    """Nothing is painting at startup, and nothing is painted again without being asked."""
    for slug in slugs:
        try:
            with open_db(campaign_db_path(settings, slug)) as db:
                _release(db)
        except (AppError, OSError, sqlite3.Error) as exc:
            logger.warning("Could not release the queued pictures of %s: %s", slug, exc)


def check_imported(campaign: Path) -> None:
    """Raise ValueError if an imported campaign holds an invalid draft."""
    with open_db(campaign / DB_FILENAME) as db, transaction(db):
        try:
            for row in db.execute(_SELECT).fetchall():
                ImageDraft(**dict(row))
        except ValidationError as exc:
            raise ValueError("Invalid image draft") from exc
        _release(db)
