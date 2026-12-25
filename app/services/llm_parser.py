"""Turn an LLM's raw reply into messages and state changes.

LLMs wrap JSON in prose or code fences and make small syntax mistakes. What cannot
be understood is shown as plain narration and never changes the campaign state.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from itertools import islice
from typing import Any

from pydantic import TypeAdapter, ValidationError

from app.errors import LlmError
from app.schemas.llm import LlmMessage, ParsedReply
from app.schemas.state import StateChanges

# Bounds the work on long replies full of braces.
MAX_OBJECT_STARTS = 50

# Matching whole strings first means commas inside them are left alone.
STRING_OR_TRAILING_COMMA = re.compile(r'("(?:\\.|[^"\\])*")|,(?=\s*[}\]])', re.DOTALL)
FENCED = re.compile(r"\A```[\w-]*[ \t]*\n(.*?)\n?```\Z", re.DOTALL)

# strict=False accepts line breaks inside strings, a common LLM mistake.
_decoder = json.JSONDecoder(strict=False)
_messages = TypeAdapter(list[LlmMessage])


def _remove_trailing_commas(text: str) -> str:
    return STRING_OR_TRAILING_COMMA.sub(lambda match: match[1] or "", text)


def _find_replies(text: str) -> Iterator[tuple[dict[str, Any], bool]]:
    """Yield each object holding messages, and whether it had to be repaired."""
    for start in islice(re.finditer(r"\{", text), MAX_OBJECT_STARTS):
        candidate = text[start.start() :]
        for repaired in (False, True):
            if repaired:
                candidate = _remove_trailing_commas(candidate)
            try:
                value, _ = _decoder.raw_decode(candidate)
            except (ValueError, RecursionError):
                continue
            if "messages" in value:
                yield value, repaired
            break


def _parse_messages(value: Any) -> list[LlmMessage]:
    """Validate the messages, leaving out empty ones."""
    try:
        messages = _messages.validate_python(value)
    except ValidationError:
        return []
    return [message for message in messages if message.text or message.action or message.check]


def parse_reply(raw: str) -> ParsedReply:
    # Reasoning models may think out loud first, sometimes with draft JSON.
    text = raw.rpartition("</think>")[2].strip()
    if not text:
        raise LlmError("The LLM sent an empty reply")

    for reply, repaired in _find_replies(text):
        messages = _parse_messages(reply["messages"])
        if not messages:
            continue
        status = "repaired" if repaired else "ok"
        requested = reply.get("state_changes")
        try:
            changes = StateChanges.model_validate({} if requested is None else requested)
        except ValidationError:
            # Applying only the valid part could, say, take payment but give no item.
            status, changes = "state_rejected", StateChanges()
        return ParsedReply(status=status, messages=messages, changes=changes)

    # The Dungeon Master was asked for JSON and has chosen prose. Artists.
    fenced = FENCED.match(text)
    shown = (fenced[1].strip() if fenced else "") or text
    return ParsedReply(
        status="raw_text", messages=[LlmMessage(text=shown)], changes=StateChanges()
    )
