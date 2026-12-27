"""Plan a campaign's secret plot once, before the first turn that can use it.

In a campaign that is already under way, the plan is made from the story so far. A plan
that fails never costs the player a turn: the story goes on without one for a while.
"""

from __future__ import annotations

import logging
import sqlite3
from typing import Any

from app.db.connection import transaction
from app.errors import AppError, LlmError
from app.schemas.blueprint import Blueprint
from app.schemas.game import TurnOut
from app.schemas.notebook import Notebook
from app.schemas.state import CampaignState
from app.services import llm_service, notebook_service, prompt_service
from app.services.llm_parser import parse_plan
from app.services.settings_service import LlmConnection
from app.services.world_atlas import Atlas

logger = logging.getLogger(__name__)

# Turns to play before trying again, so a model that cannot do it is not asked every turn.
RETRY_TURNS = 5
# From here on, a plan without a single established fact has ignored the story.
STORY_TURNS = 5


def prepare(
    db: sqlite3.Connection,
    connection: LlmConnection,
    model: str,
    campaign: dict[str, Any],
    state: CampaignState,
    *,
    summary: str | None,
    history: list[TurnOut],
    has_gap: bool,
    turns_played: int,
    options: dict[str, float | int],
    bible: Blueprint | None = None,
    atlas: Atlas | None = None,
) -> Notebook:
    """The notebook to play with, planned now if needed and possible.

    has_gap says that older turns are in neither the summary nor history. The plan then
    waits until they have been summarized, or it could contradict them.
    """
    notebook = notebook_service.read(db)
    if notebook.main is not None or has_gap or turns_played < notebook.retry_at:
        return notebook
    try:
        request = prompt_service.build_plan_prompt(
            campaign,
            state,
            history,
            summary=summary,
            context=connection.context,
            bible=bible,
            atlas=atlas,
        )
        raw = llm_service.chat(connection, model, request, options=options)
        if raw.cut_off:
            raise LlmError("The plan was cut off")
        plan = parse_plan(raw)
        if turns_played >= STORY_TURNS and not plan.established:
            raise LlmError("The plan did not build on the story")
        notebook = notebook_service.from_plan(plan, turns_played + 1, notebook)
    except AppError as exc:
        # The message never holds any of the plan.
        logger.warning("Could not plan %s: %s", campaign["slug"], exc.message)
        notebook = notebook.model_copy(update={"retry_at": turns_played + RETRY_TURNS})
    with transaction(db):
        notebook_service.write(db, notebook)
    return notebook
