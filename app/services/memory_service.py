"""The rolling summary: older turns are condensed, so a long story still fits the prompt.

A summary covers the story up to and including one turn, and is deleted with it. Undoing
past that point therefore brings back the summary before it. Summaries are written after a
turn is saved, so they never delay a turn or make it fail.
"""

from __future__ import annotations

import logging
import sqlite3
import threading

from app.config import Settings
from app.db.campaign_db import campaign_db_path
from app.db.connection import open_db, utc_now
from app.errors import AppError, LlmError, NotFound
from app.schemas.game import TurnOut
from app.schemas.memory import MAX_SUMMARY, SummaryOut
from app.services import (
    campaign_service,
    llm_service,
    prompt_service,
    relationship_service,
    settings_service,
    turn_service,
)

logger = logging.getLogger(__name__)

# In characters of transcript. The start must stay below prompt_service.MAX_HISTORY, or
# turns would leave the prompt before they are in the summary.
SUMMARIZE_AT = 18_000
KEEP_RECENT = 8_000
# The same in turns, below turn_service.HISTORY_TURNS.
SUMMARIZE_AT_TURNS = 40
KEEP_RECENT_TURNS = 10
MAX_BATCH = 24_000
# Batches after one turn. An older campaign catches up over several turns.
MAX_BATCHES = 3

# Campaigns whose summary is being written. One process, as elsewhere.
_working: set[str] = set()
_lock = threading.Lock()


def _scaled(limit: int, context: int | None) -> int:
    """A limit for the usual history, made smaller if the context has less room for it."""
    return limit * prompt_service.history_limit(context) // prompt_service.MAX_HISTORY


def _next_batch(
    db: sqlite3.Connection, context: int | None = None
) -> tuple[str | None, list]:
    """The current summary, and the turns to add to it. No turns if it is not time yet."""
    summary = turn_service.latest_summary(db)
    turns = turn_service.completed_turns(db, after=summary["turn_id"] if summary else 0)
    sizes = [prompt_service.transcript_size(turn, context) for turn in turns]
    if sum(sizes) < _scaled(SUMMARIZE_AT, context) and len(turns) < SUMMARIZE_AT_TURNS:
        return None, []
    # The latest turns are kept word for word.
    recent, end = 0, len(turns)
    keep, most = _scaled(KEEP_RECENT, context), _scaled(MAX_BATCH, context)
    while end > 0 and len(turns) - end < KEEP_RECENT_TURNS and recent < keep:
        end -= 1
        recent += sizes[end]
    batch, used = [], 0
    for turn, size in zip(turns[:end], sizes[:end], strict=True):
        if batch and used + size > most:
            break
        batch.append(turn)
        used += size
    return summary["text"] if summary else None, batch


def _moments(db: sqlite3.Connection, batch: list[TurnOut]) -> list[str]:
    """The journal entries and lasting memories from these turns, oldest first.

    Only what the player can see. Their private notes have no turn, so they are left out.
    """
    if not batch:
        return []
    # Turns in a batch follow each other, so their numbers do too.
    first = relationship_service.number_of_turn(db, batch[0].id)
    found: dict[int, list[str]] = {first + index: [] for index in range(len(batch))}
    numbers = {turn.id: first + index for index, turn in enumerate(batch)}
    for row in db.execute(
        "SELECT turn_id, text FROM journal_entries WHERE turn_id BETWEEN ? AND ? ORDER BY id",
        (batch[0].id, batch[-1].id),
    ):
        if row["turn_id"] in numbers:
            found[numbers[row["turn_id"]]].append(row["text"])
    for item in relationship_service.read_all(db):
        for event in item.events:
            if event.kind == "major" and event.turn_number in found:
                toward = item.target or "the party"
                found[event.turn_number].append(f"{item.name} toward {toward}: {event.text}")
    return [text for texts in found.values() for text in texts]


def _summarize_once(conn: sqlite3.Connection, settings: Settings, slug: str) -> bool:
    """Add one batch to the summary. Whether there was anything to add."""
    connection, model = settings_service.get_dungeon_master(conn)
    with open_db(campaign_db_path(settings, slug)) as db:
        earlier, batch = _next_batch(db, connection.context)
        moments = _moments(db, batch)
    if not batch:
        return False
    campaign = campaign_service.require_campaign(conn, slug)
    request = prompt_service.build_summary_prompt(
        campaign, earlier, batch, moments=moments, context=connection.context
    )
    options = settings_service.get_generation(conn, "summary")
    raw = llm_service.chat(connection, model, request, json_mode=False, options=options)
    if raw.cut_off:
        # The end is missing, which has the latest events.
        raise LlmError("The summary was cut off")
    text = raw.rpartition("</think>")[2].strip()[:MAX_SUMMARY]
    if not text:
        raise LlmError("The LLM sent an empty summary")
    last = batch[-1]
    with campaign_service.editing(conn, settings, slug) as db:
        # The turn may be undone by now, and SQLite may have reused its id. The player may
        # also have edited the summary this one was made from.
        turn = db.execute(
            "SELECT 1 FROM turns WHERE id = ? AND client_turn_id = ? AND status = 'complete'",
            (last.id, last.client_turn_id),
        ).fetchone()
        current = turn_service.latest_summary(db)
        if turn is None or (current["text"] if current else None) != earlier:
            return False
        db.execute(
            "INSERT INTO story_summaries (turn_id, text, created_at) VALUES (?, ?, ?)",
            (last.id, text, utc_now()),
        )
    return True


def update_summary(settings: Settings, slug: str) -> None:
    """Condense older turns if it is time. Runs in the background and never raises."""
    with _lock:
        if slug in _working:
            return
        _working.add(slug)
    try:
        # A connection of its own, as the request's is closed by now.
        with open_db(settings.global_db_path) as conn:
            for _ in range(MAX_BATCHES):
                if not _summarize_once(conn, settings, slug):
                    break
    except AppError as exc:
        # The next turn tries again. Until then the story is sent as before.
        logger.warning("Could not summarize %s: %s", slug, exc.message)
    except Exception:
        logger.exception("Could not summarize %s", slug)
    finally:
        with _lock:
            _working.discard(slug)


# --- For the player ----------------------------------------------------------


def read(db: sqlite3.Connection) -> SummaryOut:
    summary = turn_service.latest_summary(db)
    return SummaryOut(**dict(summary)) if summary else SummaryOut(text="", turn_id=None)


def edit(db: sqlite3.Connection, text: str) -> SummaryOut:
    summary = turn_service.latest_summary(db)
    if summary is None:
        raise NotFound("There is no summary yet")
    db.execute(
        "UPDATE story_summaries SET text = ? WHERE turn_id = ?", (text, summary["turn_id"])
    )
    return read(db)


def check_all(conn: sqlite3.Connection) -> None:
    """Raise ValueError if an imported database holds an invalid summary."""
    for row in conn.execute("SELECT text, turn_id FROM story_summaries"):
        if len(SummaryOut(**dict(row)).text) > MAX_SUMMARY:
            raise ValueError("A summary is too long")
