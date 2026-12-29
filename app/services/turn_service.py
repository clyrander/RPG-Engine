"""Play turns: save the player's text, ask the LLM, then store the result once.

No transaction is open while the LLM works. A turn's messages, snapshot and state
changes are saved together, so a failed turn leaves the campaign as it was.
"""

from __future__ import annotations

import json
import logging
import secrets
import sqlite3
import time
from collections.abc import Collection, Mapping
from typing import Annotated, Any

from pydantic import Field, TypeAdapter, ValidationError

from app.config import Settings
from app.db import global_db
from app.db.campaign_db import campaign_db_path
from app.db.connection import open_db, transaction, utc_now
from app.errors import AppError, Conflict, LlmError, NotFound
from app.schemas.character import Character
from app.schemas.game import TurnOut, TurnPage
from app.schemas.llm import AppMessage, ParsedReply
from app.schemas.rest import Rest, RestRequest
from app.schemas.state import StateChanges
from app.schemas.world import Position
from app.services import (
    bible_service,
    campaign_service,
    combat_service,
    context_budget,
    llm_service,
    notebook_service,
    party_service,
    plot_service,
    prompt_service,
    relationship_service,
    rest_service,
    scene_image_service,
    settings_service,
    state_service,
    world_authored,
    world_service,
)
from app.services.llm_parser import parse_changes, parse_reply
from app.services.settings_service import LlmConnection

DICE_POOL_SIZE = 10
HISTORY_TURNS = 50
INTERRUPTED = "This turn was interrupted before the Dungeon Master answered"
UNEXPECTED = "Something went wrong while playing this turn; see the server log"
CUT_OFF = (
    "The model ran out of tokens, so this reply was cut off and may be incomplete. Check the "
    "context size and any token limit in Settings and in the LLM server, or try Regenerate."
)
CUT_OFF_UNREADABLE = (
    "The model ran out of tokens, and what it had written could not be read. Check the "
    "context size and any token limit in Settings and in the LLM server"
)
STALE_DRAFT = "The turn was edited after this prompt was written"
# Between the first reply and its correction in turns.raw_reply.
CORRECTION_MARK = "\n\n--- CORRECTION ---\n\n"

logger = logging.getLogger(__name__)

_dice_pool = TypeAdapter(
    Annotated[list[Annotated[int, Field(ge=1, le=20)]], Field(min_length=DICE_POOL_SIZE)]
)


# --- Reading -----------------------------------------------------------------


def _to_turns(
    db: sqlite3.Connection,
    rows: list[sqlite3.Row],
    *,
    working: bool = False,
    drawn: Collection[str] = (),
) -> list[TurnOut]:
    """Attach messages and pictures to turns sorted by id.

    A pending turn that nobody is working on was cut off by a crash or an export.
    """
    if not rows:
        return []
    messages: dict[int, list[dict[str, Any]]] = {row["id"]: [] for row in rows}
    for message in db.execute(
        "SELECT * FROM messages WHERE turn_id BETWEEN ? AND ? ORDER BY turn_id, position",
        (rows[0]["id"], rows[-1]["id"]),
    ):
        if message["turn_id"] in messages:
            messages[message["turn_id"]].append(dict(message))
    images = {
        image["turn_id"]: dict(image)
        for image in db.execute(
            "SELECT turn_id, filename, prompt FROM scene_images WHERE turn_id BETWEEN ? AND ?",
            (rows[0]["id"], rows[-1]["id"]),
        )
    }
    turns = []
    for row in rows:
        values = {
            **dict(row),
            "messages": messages[row["id"]],
            "image": images.get(row["id"]),
            "image_pending": row["client_turn_id"] in drawn,
        }
        if row["status"] == "pending" and not working:
            values |= {"status": "failed", "error": INTERRUPTED}
        elif row["status"] == "complete":
            # A completed turn has no error, so the column holds its note.
            values |= {"note": row["error"], "error": None}
        turns.append(TurnOut(**values))
    return turns


def list_turns(settings: Settings, slug: str, *, before: int | None, limit: int) -> TurnPage:
    """The latest turns, or the ones just before a given turn id."""
    # Checked on both sides of the read, as a turn may start or finish meanwhile.
    working = campaign_service.is_generating(slug)
    drawn = scene_image_service.turns_being_drawn(slug)
    with open_db(campaign_db_path(settings, slug)) as db:
        rows = db.execute(
            """
            SELECT * FROM turns WHERE :before IS NULL OR id < :before
            ORDER BY id DESC LIMIT :limit
            """,
            {"before": before, "limit": limit + 1},
        ).fetchall()
        working = working or campaign_service.is_generating(slug)
        page = rows[:limit][::-1]
        turns = _to_turns(db, page, working=working, drawn=drawn)
        return TurnPage(turns=turns, has_more=len(rows) > limit)


def _find_turn(db: sqlite3.Connection, client_turn_id: str) -> sqlite3.Row | None:
    return db.execute(
        "SELECT id, player_text, kind, rest FROM turns WHERE client_turn_id = ?",
        (client_turn_id,),
    ).fetchone()


def _read_rest(row: sqlite3.Row | None) -> Rest | None:
    """The rest a turn is, if any. It can come from an imported campaign."""
    if row is None or row["rest"] is None:
        return None
    try:
        return Rest.model_validate_json(row["rest"])
    except ValidationError as exc:
        raise Conflict("The saved rest for this turn is damaged") from exc


def _completed_turn(db: sqlite3.Connection, slug: str, client_turn_id: str) -> TurnOut | None:
    drawn = scene_image_service.turns_being_drawn(slug)
    rows = db.execute(
        "SELECT * FROM turns WHERE client_turn_id = ? AND status = 'complete'",
        (client_turn_id,),
    ).fetchall()
    return _to_turns(db, rows, drawn=drawn)[0] if rows else None


def completed_turns(
    db: sqlite3.Connection, *, limit: int = -1, after: int = 0
) -> list[TurnOut]:
    """The latest completed turns after a turn id, oldest first. A negative limit means all."""
    rows = db.execute(
        "SELECT * FROM turns WHERE status = 'complete' AND id > ? ORDER BY id DESC LIMIT ?",
        (after, limit),
    ).fetchall()
    return _to_turns(db, rows[::-1])


def latest_summary(db: sqlite3.Connection) -> sqlite3.Row | None:
    """The summary of the older story, and the id of the last turn in it."""
    return db.execute(
        "SELECT turn_id, text FROM story_summaries ORDER BY turn_id DESC LIMIT 1"
    ).fetchone()


def completed_until(db: sqlite3.Connection, client_turn_id: str, *, limit: int) -> list[TurnOut]:
    """A completed turn and those just before it, oldest first. Empty if it is missing."""
    rows = db.execute(
        """
        SELECT * FROM turns WHERE status = 'complete' AND id <= (
            SELECT id FROM turns WHERE client_turn_id = ? AND status = 'complete'
        )
        ORDER BY id DESC LIMIT ?
        """,
        (client_turn_id, limit),
    ).fetchall()
    return _to_turns(db, rows[::-1])


# --- Playing -----------------------------------------------------------------


def _roll_dice() -> list[int]:
    return [secrets.randbelow(20) + 1 for _ in range(DICE_POOL_SIZE)]


def _begin(
    db: sqlite3.Connection,
    *,
    client_turn_id: str,
    text: str,
    model: str | None,
    replaces: int | None,
    discard_edits: bool,
    rest: Rest | None,
    ooc: bool,
) -> tuple[int, list[int], str | None]:
    """Save a pending turn and return its id, its dice and any image file to remove.

    A retry replaces the failed turn, so it always becomes the latest one, which
    snapshots rely on. It keeps its dice, so failing is no way to reroll them.
    """
    old_image = None
    with transaction(db):
        if replaces is not None:
            state_service.roll_back(db, replaces, discard_edits=discard_edits)
            old_image = scene_image_service.find_filename(db, replaces)
            # Under the new name it is replaced below like a failed turn, dice and all.
            db.execute(
                "UPDATE turns SET client_turn_id = ? WHERE id = ?", (client_turn_id, replaces)
            )
        if rest is not None:
            # After the rollback, and before anything is saved.
            state = state_service.read_state(db)
            rest_service.check_allowed(state.characters or [], in_combat=state.in_combat)
        # This campaign is reserved for us, so any other pending turn is dead.
        db.execute(
            "UPDATE turns SET status = 'failed', error = ? WHERE status = 'pending'",
            (INTERRUPTED,),
        )
        earlier = db.execute(
            "SELECT dice_pool FROM turns WHERE client_turn_id = ?", (client_turn_id,)
        ).fetchone()
        try:
            dice = _dice_pool.validate_json(earlier["dice_pool"]) if earlier else _roll_dice()
        except ValidationError:
            dice = _roll_dice()
        db.execute("DELETE FROM turns WHERE client_turn_id = ?", (client_turn_id,))
        cursor = db.execute(
            """
            INSERT INTO turns
                (client_turn_id, status, player_text, dice_pool, model, created_at, kind, rest)
            VALUES (?, 'pending', ?, ?, ?, ?, ?, ?)
            """,
            (
                client_turn_id,
                text,
                json.dumps(dice),
                model,
                utc_now(),
                rest.kind if rest else "ooc" if ooc else "play",
                rest.model_dump_json() if rest else None,
            ),
        )
    return cursor.lastrowid, dice, old_image


def _app_message(note: str) -> AppMessage:
    return AppMessage(text=note, dice=getattr(note, "dice", []))


def _complete(
    db: sqlite3.Connection,
    turn_id: int,
    raw: str | None,
    reply: ParsedReply,
    death_rolls: Mapping[int, int],
    position: Position | None,
    rest: Rest | None,
    *,
    exchange: combat_service.Exchange | None,
    lead_id: int | None,
    was_in_combat: bool,
    moves_notebook: bool,
    told_encounter: bool,
    note: str | None,
) -> None:
    with transaction(db):
        state_service.save_snapshot(db, turn_id)
        # First, as the Dungeon Master was told the results before writing the answer.
        results = party_service.apply_death_saves(db, death_rolls)
        if rest is not None:
            results += rest_service.apply(db, rest)
        # Without readable changes, the turns in the fight have not been played.
        if exchange is not None and reply.status in ("ok", "repaired"):
            combat_service.advance(db, exchange)
        if told_encounter:
            # Before a journey in this turn, which can lead to another one.
            world_authored.finish_encounter(db)
        notes = state_service.apply_changes(db, turn_id, reply.changes, position)
        if moves_notebook:
            # Before the outcome is saved, or it would look like an edit by the player.
            notebook_service.advance(
                db, turn_id, reply.notebook, lead_id=lead_id, was_in_combat=was_in_combat
            )
        state_service.save_outcome(db, turn_id)
        messages = [
            *map(_app_message, results),
            *reply.messages,
            *map(_app_message, notes),
        ]
        db.executemany(
            """
            INSERT INTO messages (turn_id, position, speaker, type, action, text, dice)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    turn_id,
                    position,
                    item.speaker,
                    item.type,
                    item.action,
                    item.text,
                    json.dumps([dice.model_dump() for dice in getattr(item, "dice", [])]),
                )
                for position, item in enumerate(messages)
            ],
        )
        db.execute(
            """
            UPDATE turns
            SET status = 'complete', parse_status = ?, raw_reply = ?, completed_at = ?, error = ?,
                scene_brief = ?
            WHERE id = ?
            """,
            (
                reply.status,
                raw,
                utc_now(),
                note,
                reply.brief.model_dump_json() if reply.brief else None,
                turn_id,
            ),
        )


def _ask(
    connection: LlmConnection,
    model: str,
    slug: str,
    prompt: prompt_service.TurnPrompt,
    options: dict[str, float | int],
) -> tuple[llm_service.Reply, ParsedReply, str | None]:
    """The raw reply, what it says, and a note for the player if something is wrong."""
    raw = llm_service.chat(connection, model, prompt.messages, options=options)
    # Only totals: a size for each part would tell how much is in the secret notebook.
    logger.info(
        "Prompt for %s: about %d tokens, and %s by the provider's count",
        slug,
        context_budget.estimate_tokens(prompt.messages),
        "unknown" if raw.prompt_tokens is None else raw.prompt_tokens,
    )
    if prompt.warning:
        logger.warning("%s: %s", slug, prompt.warning)
    try:
        reply = parse_reply(raw)
    except LlmError as exc:
        if raw.cut_off:
            raise LlmError(CUT_OFF_UNREADABLE) from exc
        raise
    notes = [prompt.warning, CUT_OFF if raw.cut_off else None]
    return raw, reply, " ".join(filter(None, notes)) or None


def _story_of(reply: ParsedReply) -> list[tuple[str, str | None, str]]:
    return [
        (item.speaker, item.action, item.text)
        for item in reply.messages
        if item.type != "dice_check"
    ]


def _ask_again(
    connection: LlmConnection,
    model: str,
    prompt: prompt_service.TurnPrompt,
    raw: llm_service.Reply,
    reply: ParsedReply,
    mismatches: list[str],
    characters: list[Character],
    dice: list[int],
    options: dict[str, float | int],
) -> tuple[str, str | None, ParsedReply]:
    """The outcome for the log, the raw correction if there is one, and the reply to use.

    The first reply is kept unless the new one is valid and free of mismatches.
    """
    if raw.cut_off:
        return "skipped_cut_off", None, reply
    request = prompt_service.build_correction_prompt(
        prompt.messages, raw, mismatches=mismatches, problems=reply.problems
    )
    if not context_budget.fits(request, connection.context):
        return "skipped_context", None, reply
    try:
        answer = llm_service.chat(connection, model, request, options=options)
    except LlmError:
        return "failed", None, reply
    if answer.cut_off:
        return "kept_invalid", answer, reply
    try:
        if not mismatches:
            update = {"changes": parse_changes(answer), "status": "repaired", "problems": []}
            return "corrected", answer, reply.model_copy(update=update)
        corrected = parse_reply(answer)
    except LlmError:
        return "kept_invalid", answer, reply
    if corrected.status not in ("ok", "repaired"):
        return "kept_invalid", answer, reply
    if not party_service.has_same_checks(reply.messages, corrected.messages):
        return "kept_changed_checks", answer, reply
    # With the same story, only the claim about it was changed.
    if _story_of(corrected) == _story_of(reply) or party_service.find_mismatches(
        corrected.messages, characters, dice
    ):
        return "kept_mismatch", answer, reply
    return "corrected", answer, corrected


def _correct(
    connection: LlmConnection,
    model: str,
    slug: str,
    prompt: prompt_service.TurnPrompt,
    raw: llm_service.Reply,
    reply: ParsedReply,
    characters: list[Character],
    dice: list[int],
    options: dict[str, float | int],
    *,
    enabled: bool,
) -> tuple[str, ParsedReply]:
    """Give the LLM one chance to correct a reply that contradicts the dice or has invalid
    state changes. Nothing is saved yet, and a failure here never costs the turn."""
    mismatches = party_service.find_mismatches(reply.messages, characters, dice)
    is_invalid = reply.status == "state_rejected"
    if not mismatches and not is_invalid:
        return raw, reply
    if mismatches:
        reason = "both" if is_invalid else "story_mismatch"
    else:
        reason = "invalid_state"
    outcome, answer, started = "disabled", None, time.monotonic()
    if enabled:
        outcome, answer, reply = _ask_again(
            connection, model, prompt, raw, reply, mismatches, characters, dice, options
        )
    # Never what the replies say or how long they are, as they may hold secrets.
    logger.warning(
        "correct_replies in %s: reason=%s outcome=%s seconds=%.1f model=%s",
        slug,
        reason,
        outcome,
        time.monotonic() - started,
        model,
    )
    return (raw if answer is None else f"{raw}{CORRECTION_MARK}{answer}"), reply


def _play(
    conn: sqlite3.Connection,
    settings: Settings,
    db: sqlite3.Connection,
    campaign: dict[str, Any],
    *,
    client_turn_id: str,
    text: str,
    replaces: int | None = None,
    discard_edits: bool = False,
    rest: Rest | None = None,
    ooc: bool = False,
) -> TurnOut:
    """Play a turn in a campaign reserved by the caller, replacing another if given."""
    is_quiet = rest is not None and not rest.narrate
    # First, so missing settings change nothing. A quiet rest works without any.
    connection, model = (None, None) if is_quiet else settings_service.get_dungeon_master(conn)
    turn_id, dice, old_image = _begin(
        db,
        client_turn_id=client_turn_id,
        text=text,
        model=model,
        replaces=replaces,
        discard_edits=discard_edits,
        rest=rest,
        ooc=ooc,
    )
    try:
        scene_image_service.remove_file(settings, campaign["slug"], old_image)
        # One read transaction, as the player can start another world at any time.
        db.execute("BEGIN")
        try:
            state = state_service.read_state(db)
            atlas = world_service.read_atlas(db)
        finally:
            db.execute("ROLLBACK")
        # Only worked out here for the prompt; _complete() stores the result.
        # Talking to the Dungeon Master takes no time, so nobody gets closer to death.
        dying = [] if ooc else state.characters or []
        death_rolls, dice = party_service.assign_death_saves(dying, dice)
        state.characters, death_saves = party_service.make_death_saves(
            state.characters or [], death_rolls
        )
        lead = None
        exchange = None
        if state.in_combat and not ooc:
            exchange = combat_service.plan_exchange(state.combat, state.characters)
        rest_notes: list[str] = []
        note = None
        # Talking to the Dungeon Master leaves the plot alone.
        moves_notebook = not ooc
        told_encounter = False
        # Only for turns that can be illustrated now. Others get one if it is ever needed.
        wants_brief = not ooc and settings_service.read(conn).image_provider != "disabled"
        if rest is not None:
            # Nothing happens on the road while the party sleeps.
            state.journeys = None
            state.characters, rest_notes = rest_service.rest_party(state.characters, rest)
        if is_quiet:
            raw, reply = None, ParsedReply(status=None, messages=[], changes=StateChanges())
        else:
            summary = latest_summary(db)
            after = summary["turn_id"] if summary else 0
            history = completed_turns(db, limit=HISTORY_TURNS, after=after)
            played = relationship_service.turns_played(db)
            bible = bible_service.read(db)
            if ooc:
                # Asked about its plans, the Dungeon Master has nothing to give away.
                state.notebook = None
            else:
                context = connection.context
                size = sum(prompt_service.transcript_size(turn, context) for turn in history)
                state.notebook = plot_service.prepare(
                    db,
                    connection,
                    model,
                    campaign,
                    state,
                    summary=summary["text"] if summary else None,
                    history=history,
                    has_gap=len(history) == HISTORY_TURNS
                    or size > prompt_service.history_limit(context),
                    turns_played=played,
                    options=settings_service.get_generation(conn, "plan"),
                    bible=bible,
                    atlas=atlas,
                )
            if rest is None:
                lead = notebook_service.choose_lead(
                    state.notebook, played + 1, in_combat=state.in_combat
                )
            prompt = prompt_service.build_prompt(
                campaign,
                state,
                history,
                lead=lead,
                exchange=exchange,
                summary=summary["text"] if summary else None,
                player_text=text,
                dice_pool=dice,
                death_saves=death_saves,
                turns_played=played,
                rest=rest_notes,
                ooc=ooc,
                context=connection.context,
                bible=bible,
                atlas=atlas,
                brief=wants_brief,
            )
            # If it had to be left out, a threat must not move on unseen either.
            moves_notebook = prompt.has_notebook
            told_encounter = prompt.has_encounter
            options = settings_service.get_generation(conn, "turn")
            raw, reply, note = _ask(connection, model, campaign["slug"], prompt, options)
            unstructured, checks = party_service.count_checks(reply.messages, state.characters)
            if unstructured:
                logger.warning(
                    "unstructured_check in %s: %d of %d party checks by the model %s",
                    campaign["slug"],
                    unstructured,
                    checks,
                    model,
                )
            dice = party_service.with_enough_dice(reply.messages, dice)
            raw, reply = _correct(
                connection,
                model,
                campaign["slug"],
                prompt,
                raw,
                reply,
                state.characters,
                dice,
                options,
                enabled=settings_service.read(conn).correct_replies,
            )
        # One that was not asked for is not kept.
        if not wants_brief:
            reply.brief = None
        # From the sheets the Dungeon Master saw, even if they were edited meanwhile.
        reply.messages = party_service.resolve_checks(reply.messages, state.characters, dice)
        if rest is not None:
            # The app knows how long a rest is, and nobody travels in their sleep.
            reply.changes.hours_passed = rest_service.HOURS[rest.kind]
            reply.changes.travel = None
        if ooc and reply.changes.hours_passed is None:
            reply.changes.hours_passed = 0
        _complete(
            db,
            turn_id,
            raw,
            reply,
            death_rolls,
            state.position,
            rest,
            exchange=exchange,
            lead_id=lead.id if lead else None,
            was_in_combat=state.in_combat,
            moves_notebook=moves_notebook,
            told_encounter=told_encounter,
            note=note,
        )
    except BaseException as exc:
        db.execute(
            "UPDATE turns SET status = 'failed', error = ? WHERE id = ?",
            (exc.message if isinstance(exc, AppError) else UNEXPECTED, turn_id),
        )
        raise
    global_db.mark_played(conn, campaign["slug"])
    return _completed_turn(db, campaign["slug"], client_turn_id)


def play_turn(
    conn: sqlite3.Connection,
    settings: Settings,
    slug: str,
    *,
    client_turn_id: str,
    text: str,
    ooc: bool = False,
) -> TurnOut:
    path = campaign_db_path(settings, slug)
    with open_db(path) as db:
        if done := _completed_turn(db, slug, client_turn_id):
            return done

    with campaign_service.generating(conn, slug) as campaign, open_db(path) as db:
        # The same turn may have finished just before the campaign was reserved.
        if done := _completed_turn(db, slug, client_turn_id):
            return done
        # Retrying a failed rest is still that rest, with the same rolls.
        failed = _find_turn(db, client_turn_id)
        return _play(
            conn,
            settings,
            db,
            campaign,
            client_turn_id=client_turn_id,
            text=text,
            rest=_read_rest(failed),
            ooc=ooc or (failed is not None and failed["kind"] == "ooc"),
        )


def play_rest(
    conn: sqlite3.Connection, settings: Settings, slug: str, request: RestRequest
) -> TurnOut:
    """Rest as a turn, so that it can be undone and appears in the story."""
    client_turn_id = request.client_turn_id
    with (
        campaign_service.generating(conn, slug) as campaign,
        open_db(campaign_db_path(settings, slug)) as db,
    ):
        if done := _completed_turn(db, slug, client_turn_id):
            return done
        rest = _read_rest(_find_turn(db, client_turn_id)) or rest_service.plan(
            request.kind,
            state_service.read_state(db).characters or [],
            request.hit_dice,
            recover=request.recover,
            narrate=request.narrate,
        )
        return _play(
            conn,
            settings,
            db,
            campaign,
            client_turn_id=client_turn_id,
            text=request.text or rest_service.DEFAULT_TEXTS[rest.kind],
            rest=rest,
        )


# --- Editing -----------------------------------------------------------------


def edit_turn(
    conn: sqlite3.Connection,
    settings: Settings,
    slug: str,
    *,
    client_turn_id: str,
    texts: Mapping[int, str],
) -> TurnOut:
    """Reword what the Dungeon Master wrote in the latest completed turn.

    Only that one, as earlier turns may be in the summary already. Dice checks are the
    app's own results, so they cannot be changed.
    """
    path = campaign_db_path(settings, slug)
    # Reserved, as a turn being played has the latest turn in its prompt.
    with campaign_service.generating(conn, slug), open_db(path) as db:
        with transaction(db):
            row = _find_turn(db, client_turn_id)
            if row is None:
                raise NotFound("Turn not found")
            latest = db.execute("SELECT MAX(id) FROM turns WHERE status = 'complete'")
            if latest.fetchone()[0] != row["id"]:
                raise Conflict("Only the latest turn can be edited")
            story = "SELECT text FROM messages WHERE turn_id = ? ORDER BY position"
            before = [item["text"] for item in db.execute(story, (row["id"],))]
            for position, text in texts.items():
                changed = db.execute(
                    """
                    UPDATE messages SET edited = edited OR text <> :text, text = :text
                    WHERE turn_id = :turn AND position = :position AND type <> 'dice_check'
                    """,
                    {"text": text, "turn": row["id"], "position": position},
                )
                if changed.rowcount == 0:
                    raise Conflict("Only the Dungeon Master's own text can be edited")
            if [item["text"] for item in db.execute(story, (row["id"],))] != before:
                # It may no longer tell what is seen.
                db.execute("UPDATE turns SET scene_brief = NULL WHERE id = ?", (row["id"],))
                db.execute(
                    "UPDATE image_drafts SET status = 'draft', note = ? WHERE turn_id = ?",
                    (STALE_DRAFT, row["id"]),
                )
        return _completed_turn(db, slug, client_turn_id)


# --- Undoing and regenerating ------------------------------------------------


def undo_turn(
    conn: sqlite3.Connection,
    settings: Settings,
    slug: str,
    *,
    client_turn_id: str,
    discard_edits: bool,
) -> None:
    """Delete the latest completed turn and roll back what it changed.

    The turn is named by client_turn_id because SQLite reuses the id of a deleted last
    turn, so a late or repeated request could otherwise undo a newer one.
    """
    path = campaign_db_path(settings, slug)
    # Reserved, as a turn being played has the latest turn in its prompt.
    with campaign_service.generating(conn, slug), open_db(path) as db, transaction(db):
        row = _find_turn(db, client_turn_id)
        if row is None:
            raise NotFound("Turn not found")
        # First, as it needs the snapshot and finds journal entries by their turn.
        state_service.roll_back(db, row["id"], discard_edits=discard_edits)
        old_image = scene_image_service.find_filename(db, row["id"])
        db.execute("DELETE FROM turns WHERE id = ?", (row["id"],))
    # Only once that is committed, so a failed undo never loses the image.
    scene_image_service.remove_file(settings, slug, old_image)


def regenerate_turn(
    conn: sqlite3.Connection,
    settings: Settings,
    slug: str,
    *,
    client_turn_id: str,
    new_client_turn_id: str,
    discard_edits: bool,
) -> TurnOut:
    """Replace the latest completed turn with a new answer to the same text and dice.

    The old turn is gone before the LLM is asked. If that fails, the new turn is an
    ordinary failed one, which play_turn() or the same request again retries.
    """
    path = campaign_db_path(settings, slug)
    with open_db(path) as db:
        if _find_turn(db, client_turn_id) is None:
            if done := _completed_turn(db, slug, new_client_turn_id):
                return done

    with campaign_service.generating(conn, slug) as campaign, open_db(path) as db:
        old, new = _find_turn(db, client_turn_id), _find_turn(db, new_client_turn_id)
        if old is not None:
            if new is not None:
                raise Conflict("The new turn needs an id that is not in use")
            return _play(
                conn,
                settings,
                db,
                campaign,
                client_turn_id=new_client_turn_id,
                text=old["player_text"],
                replaces=old["id"],
                discard_edits=discard_edits,
                rest=_read_rest(old),
                ooc=old["kind"] == "ooc",
            )
        if new is None:
            raise NotFound("Turn not found")
        # An earlier request already replaced the old turn, and may have finished
        # just before the campaign was reserved.
        if done := _completed_turn(db, slug, new_client_turn_id):
            return done
        return _play(
            conn,
            settings,
            db,
            campaign,
            client_turn_id=new_client_turn_id,
            text=new["player_text"],
            rest=_read_rest(new),
            ooc=new["kind"] == "ooc",
        )
