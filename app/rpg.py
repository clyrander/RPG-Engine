"""Party RPG rules: d20 rolls, ability checks, initiative and PARTY/ROLL tag parsing."""

from __future__ import annotations

import json
import logging
import random
import re
from typing import Optional

logger = logging.getLogger("clyrander.rpg")

DEFAULT_ABILITY_SCORE = 10

# --- dice --------------------------------------------------------------------


def ability_mod(score: int) -> int:
    return (score - 10) // 2


def roll_d20(modifier: int = 0, advantage: bool = False, disadvantage: bool = False) -> dict:
    """Roll a d20; advantage and disadvantage together cancel out to a single roll."""
    count = 2 if advantage != disadvantage else 1
    raw_rolls = [random.randint(1, 20) for _ in range(count)]
    chosen = min(raw_rolls) if disadvantage else max(raw_rolls)
    return {"raw_rolls": raw_rolls, "chosen": chosen, "modifier": modifier, "total": chosen + modifier}


def roll_check(attr_score: int, dc: int, advantage: bool = False, disadvantage: bool = False) -> dict:
    """Roll an ability check; meeting the DC succeeds (no automatic result on a natural 1 or 20)."""
    roll = roll_d20(ability_mod(attr_score), advantage, disadvantage)
    return {**roll, "dc": dc, "success": roll["total"] >= dc}


# --- tag parsing -------------------------------------------------------------

RPG_TAG_RE = re.compile(r"<!--\s*(?P<tag>PARTY|ROLL)\s*:(?P<body>.*?)-->", re.IGNORECASE | re.DOTALL)
RPG_FIELD_RE = re.compile(
    r"\b(?P<key>name|hp_delta|note|actor|stat|dc|reason)\s*=\s*"
    r"(?:\"(?P<v1>[^\"]*)\"|\u201c(?P<v2>[^\u201d]*)\u201d|'(?P<v3>[^']*)')",
    re.IGNORECASE,
)
# Some models wrap the comment in a code fence; drop empty fences left behind.
EMPTY_FENCE_RE = re.compile(r"```[a-zA-Z]*\s*```")


def _parse_int(value: Optional[str]) -> Optional[int]:
    try:
        return int((value or "").replace("\u2212", "-"))  # unicode minus
    except ValueError:
        return None


def parse_rpg_tags(text: str) -> tuple[str, list[dict], list[dict]]:
    """Return (clean_text, party_updates, roll_requests), with every PARTY/ROLL tag stripped.

    party_updates: {"name": str, "hp_delta": int, "note": str}; a missing hp_delta becomes 0.
    roll_requests: {"actor": str, "stat": str, "dc": int, "reason": str}.
    Malformed tags are logged and skipped, but still removed from the text.
    """
    party: list[dict] = []
    rolls: list[dict] = []
    for match in RPG_TAG_RE.finditer(text or ""):
        fields: dict[str, str] = {}
        for m in RPG_FIELD_RE.finditer(match.group("body")):
            fields[m.group("key").lower()] = (m.group("v1") or m.group("v2") or m.group("v3") or "").strip()
        if match.group("tag").upper() == "PARTY":
            name, hp_delta = fields.get("name"), _parse_int(fields.get("hp_delta") or "0")
            if name and hp_delta is not None:
                party.append({"name": name, "hp_delta": hp_delta, "note": fields.get("note", "")})
                continue
        else:
            actor, stat, dc = fields.get("actor"), fields.get("stat"), _parse_int(fields.get("dc"))
            if actor and stat and dc is not None:
                rolls.append({"actor": actor, "stat": stat.lower(), "dc": dc, "reason": fields.get("reason", "")})
                continue
        logger.warning("Ignoring malformed RPG tag: %r", match.group(0)[:200])
    clean = RPG_TAG_RE.sub("", text or "")
    clean = EMPTY_FENCE_RE.sub("", clean)
    clean = re.sub(r"\n{3,}", "\n\n", clean).strip()
    return clean, party, rolls


# --- initiative --------------------------------------------------------------

def _dex_score(combatant: dict) -> int:
    """Read dex from "attributes" (dict) or "attributes_json" (string), defaulting to 10."""
    attributes = combatant.get("attributes")
    try:
        if attributes is None:
            attributes = json.loads(combatant.get("attributes_json") or "{}")
        return int(attributes.get("dex", DEFAULT_ABILITY_SCORE))
    except (AttributeError, TypeError, ValueError):
        return DEFAULT_ABILITY_SCORE


def build_initiative_order(members: list[dict], enemies: list[dict]) -> list[dict]:
    """Roll initiative (d20 + dex modifier) for everyone, highest first.

    Returns copies of the input dicts with "side" ('party' | 'enemy'), "initiative" and
    "initiative_roll" added. Ties go to the higher dex modifier, then to input order (party first).
    """
    order: list[dict] = []
    for side, combatants in (("party", members), ("enemy", enemies)):
        for combatant in combatants:
            roll = roll_d20(ability_mod(_dex_score(combatant)))
            order.append({**combatant, "side": side, "initiative": roll["total"], "initiative_roll": roll})
    order.sort(key=lambda c: (c["initiative"], c["initiative_roll"]["modifier"]), reverse=True)
    return order
