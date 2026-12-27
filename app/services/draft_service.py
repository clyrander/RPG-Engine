"""Let the LLM draft parts of a blueprint. Nothing is stored, as the draft is in the browser.

A draft is full of secrets, so nothing of it may be logged or repeated in an error.
"""

from __future__ import annotations

import sqlite3

from app.errors import Conflict, LlmError, MatureNotConfirmed, NotFound
from app.schemas.blueprint import DraftOut, DraftRequest
from app.schemas.common import MATURE_RATINGS
from app.services import (
    blueprint_service,
    context_budget,
    draft_forms,
    draft_prompt,
    draft_reply,
    llm_service,
    settings_service,
)
from app.services.llm_parser import parse_draft


def _check(request: DraftRequest) -> None:
    """Refuse what cannot work before anything is billed."""
    blueprint = request.blueprint
    if blueprint.content_rating in MATURE_RATINGS and not request.confirm_mature:
        raise MatureNotConfirmed("Confirm that you are 18 or older and want mature content")
    blueprint_service.review(blueprint)  # for its size
    if request.entry is not None:
        keys, index = draft_forms.split_entry(request.entry)
        if index >= len(draft_forms.follow(blueprint.model_dump(by_alias=True), keys)):
            raise NotFound("There is no such entry in the draft")
    if not draft_forms.form_for(request):
        raise Conflict("There is nothing empty to fill in here")


def generate(conn: sqlite3.Connection, request: DraftRequest) -> DraftOut:
    """Write the sections asked for. A failure changes nothing."""
    _check(request)
    connection, model = settings_service.get_dungeon_master(conn)
    options = settings_service.get_generation(conn, "draft")
    prompt = draft_prompt.build(request, connection.context)
    if not context_budget.fits(prompt, connection.context):
        # The server would cut the rules, and with them the boundaries.
        raise Conflict("The context size in Settings is too small to draft this")
    raw = llm_service.chat(connection, model, prompt, options=options)
    if raw.cut_off:
        raise LlmError(
            "The draft was cut off, as the model ran out of tokens. Draft less at a time, or "
            "raise Max tokens for campaign drafts in Settings"
        )
    blueprint, sections = draft_reply.apply(request, parse_draft(raw))
    blueprint_service.review(blueprint)
    written = blueprint.model_dump(mode="json", by_alias=True)
    return DraftOut(sections={section: written[section] for section in sections})
