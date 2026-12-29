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
from app.schemas.notebook import NotebookUpdate, StoryPlan
from app.schemas.scene_image import ScenePrompt
from app.schemas.state import StateChanges

# Bounds the work on long replies full of braces.
MAX_OBJECT_STARTS = 50
# Invalid state changes explained to the LLM.
MAX_PROBLEMS = 10

# Matching whole strings first means commas inside them are left alone.
STRING_OR_TRAILING_COMMA = re.compile(r'("(?:\\.|[^"\\])*")|,(?=\s*[}\]])', re.DOTALL)
FENCED = re.compile(r"\A```[\w-]*[ \t]*\n(.*?)\n?```\Z", re.DOTALL)

# The start of a JSON object, unlike the braces around weighted tags.
JSON_START = re.compile(r'\{\s*"|"characters"')

# A name that no story would use, so that it can be found in a reply that is not JSON.
NOTEBOOK_KEY = "dm_notebook"
SECRET_START = re.compile(rf"{NOTEBOOK_KEY}|<think>", re.IGNORECASE)

# strict=False accepts line breaks inside strings, a common LLM mistake.
_decoder = json.JSONDecoder(strict=False)
_messages = TypeAdapter(list[LlmMessage])


def _remove_trailing_commas(text: str) -> str:
    return STRING_OR_TRAILING_COMMA.sub(lambda match: match[1] or "", text)


def _find_objects(text: str, key: str) -> Iterator[tuple[dict[str, Any], bool]]:
    """Yield each object holding a key, and whether it had to be repaired."""
    for start in islice(re.finditer(r"\{", text), MAX_OBJECT_STARTS):
        candidate = text[start.start() :]
        for repaired in (False, True):
            if repaired:
                candidate = _remove_trailing_commas(candidate)
            try:
                value, _ = _decoder.raw_decode(candidate)
            except (ValueError, RecursionError):
                continue
            if key in value:
                yield value, repaired
            break


def _parse_messages(value: Any) -> list[LlmMessage]:
    """Validate the messages, leaving out empty ones."""
    try:
        messages = _messages.validate_python(value)
    except ValidationError:
        return []
    return [message for message in messages if message.text or message.action or message.check]


def _without_secrets(text: str) -> str:
    """An unreadable reply up to the notebook or unfinished thoughts, as the player sees it."""
    if not (secret := SECRET_START.search(text)):
        return text
    # What is left of the syntax around it, such as an opening brace, says nothing.
    shown = text[: secret.start()].rstrip("{,\"'`\\ \t\r\n")
    return re.sub(r"\A```[\w-]*\s*", "", shown)


def parse_plan(raw: str) -> StoryPlan:
    """Read the plan of a campaign. Errors never repeat any of it."""
    text = raw.rpartition("</think>")[2]
    for value, _ in _find_objects(text, "main"):
        try:
            return StoryPlan.model_validate(value)
        except ValidationError:
            continue
    raise LlmError("The plan could not be read")


def parse_draft(raw: str) -> dict[str, Any]:
    """Read parts of a blueprint, not yet checked. Errors never repeat any of it."""
    text = raw.rpartition("</think>")[2]
    # Its own key, as names such as factions are also found deeper inside. A part of a broken
    # reply could otherwise be taken for the whole.
    for value, _ in _find_objects(text, "draft"):
        if isinstance(value["draft"], dict):
            return value["draft"]
    raise LlmError("The draft could not be read. Try again, or use another model")


def parse_scene(raw: str) -> ScenePrompt | None:
    """Read a structured image prompt, or None if the reply is a line of tags instead."""
    text = raw.rpartition("</think>")[2].partition("<think>")[0]
    for value, _ in _find_objects(text, "characters"):
        try:
            scene = ScenePrompt.model_validate(value)
        except ValidationError:
            continue
        if scene.characters or any(scene.scene.model_dump().values()):
            return scene
    # Half a JSON object must not be drawn as if it were tags.
    if JSON_START.search(text):
        raise LlmError("The translator's JSON could not be read")
    return None


def _problems(exc: ValidationError) -> list[str]:
    """Where the state changes are invalid and why, without repeating the values."""
    errors = exc.errors(include_url=False, include_context=False, include_input=False)
    return [
        f"{'.'.join(map(str, ('state_changes', *error['loc'])))}: {error['msg']}"
        for error in errors[:MAX_PROBLEMS]
    ]


def parse_changes(raw: str) -> StateChanges:
    """Read corrected state changes. Having none at all is no correction."""
    text = raw.rpartition("</think>")[2]
    for value, _ in _find_objects(text, "state_changes"):
        try:
            changes = StateChanges.model_validate(value["state_changes"])
        except ValidationError:
            continue
        if changes != StateChanges():
            return changes
    raise LlmError("The corrected state changes could not be read")


def parse_reply(raw: str) -> ParsedReply:
    # Reasoning models may think out loud first, sometimes with draft JSON.
    text = raw.rpartition("</think>")[2].strip()
    if not text:
        raise LlmError("The LLM sent an empty reply")

    for reply, repaired in _find_objects(text, "messages"):
        messages = _parse_messages(reply["messages"])
        if not messages:
            continue
        status = "repaired" if repaired else "ok"
        problems: list[str] = []
        requested = reply.get("state_changes")
        try:
            changes = StateChanges.model_validate({} if requested is None else requested)
        except ValidationError as exc:
            # Applying only the valid part could, say, take payment but give no item.
            status, changes, problems = "state_rejected", StateChanges(), _problems(exc)
        secrets = reply.get(NOTEBOOK_KEY)
        notebook = NotebookUpdate.model_validate(secrets if isinstance(secrets, dict) else {})
        return ParsedReply(
            status=status,
            messages=messages,
            changes=changes,
            problems=problems,
            notebook=notebook,
        )

    # The Dungeon Master was asked for JSON and has chosen prose. Artists.
    text = _without_secrets(text)
    if not text:
        raise LlmError("The LLM sent a reply that could not be read")
    fenced = FENCED.match(text)
    shown = (fenced[1].strip() if fenced else "") or text
    return ParsedReply(
        status="raw_text", messages=[LlmMessage(text=shown)], changes=StateChanges()
    )
