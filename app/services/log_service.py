"""Readable logs of a campaign's story. Failed turns are not part of the story."""

from __future__ import annotations

import json
from typing import Any

from app.config import Settings
from app.db.campaign_db import campaign_db_path
from app.db.connection import open_db, utc_now
from app.schemas.game import MessageOut, TurnOut
from app.services import turn_service


def _read_story(settings: Settings, slug: str) -> list[TurnOut]:
    with open_db(campaign_db_path(settings, slug)) as db:
        return turn_service.completed_turns(db)


def json_log(settings: Settings, campaign: dict[str, Any]) -> str:
    fields = {"created_at", "kind", "player_text", "messages"}
    log = {
        "slug": campaign["slug"],
        "display_name": campaign["display_name"],
        "description": campaign["description"],
        "system_tag": campaign["system_tag"],
        "exported_at": utc_now(),
        "turns": [
            turn.model_dump(include=fields) for turn in _read_story(settings, campaign["slug"])
        ],
    }
    return json.dumps(log, ensure_ascii=False, indent=2)


def _markdown_message(message: MessageOut) -> str:
    if message.type == "dice_check":
        return f"`Dice check` {message.text}"
    action = f" *({message.action})*" if message.action else ""
    if message.type == "narration":
        return f"{message.text}{action}"
    return f"**{message.speaker}**{action}: {message.text}"


def markdown_log(settings: Settings, campaign: dict[str, Any]) -> str:
    parts = [f"# {campaign['display_name']}"]
    if campaign["description"]:
        parts.append(campaign["description"])
    parts.append(f"Exported {utc_now()[:10]}")
    for turn in _read_story(settings, campaign["slug"]):
        parts.append("---")
        if turn.kind == "ooc":
            parts.append("*Out of character:*")
        # Every line needs the marker, or the quote ends early.
        parts.append("\n".join(f"> {line}" for line in turn.player_text.splitlines()))
        parts.extend(_markdown_message(message) for message in turn.messages)
    return "\n\n".join(parts) + "\n"
