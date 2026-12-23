"""Parser for the bracketed campaign tags: XP, GOLD, ITEM_ADD, ITEM_USE and CLUE.

Pure text handling; app/campaign.py applies the parsed operations to the database.
"""

from __future__ import annotations

import logging
import re
from typing import Optional

logger = logging.getLogger("clyrander.campaign_tags")

ITEM_CATEGORIES = ("weapon", "armor", "consumable", "misc", "valuable")
CLUE_TYPES = ("clue", "document", "letter", "rumor")

MAX_NAME_LENGTH = 120
MAX_NOTES_LENGTH = 300
MAX_TITLE_LENGTH = 160
MAX_CONTENT_LENGTH = 4000
MAX_QTY = 9999
MAX_XP_AWARD = 100_000
MAX_SILVER = 1_000_000_000

_TAGS = r"XP|GOLD|ITEM[_ -]?ADD|ITEM[_ -]?USE|CLUE"
# [TAG: ...] where the body may hold one level of nested brackets, e.g. "[illegible]" in a letter.
# The <!-- TAG: ... --> form is accepted too, because the other engine tags are HTML comments.
# "wrap" removes Markdown around the tag, but only when it is the same on both sides.
CAMPAIGN_TAG_RE = re.compile(
    rf"(?P<wrap>[*_`]{{0,3}})(?:"
    rf"\[\s*(?P<tag>{_TAGS})\s*:(?P<body>(?:[^\[\]]|\[[^\[\]]*\])*)\]"
    rf"|<!--\s*(?P<ctag>{_TAGS})\s*:(?P<cbody>.*?)-->"
    rf")(?P=wrap)",
    re.IGNORECASE | re.DOTALL,
)
# A tag that was never closed, e.g. because the reply hit the token limit. Removed, never applied.
# A cut-off clue can span several lines, so it goes all the way to the end of the reply.
_UNCLOSED_RE = re.compile(rf"\[\s*CLUE\s*:[^\[\]]*\Z|\[\s*(?:{_TAGS})\s*:[^\n]*$", re.IGNORECASE | re.MULTILINE)
# Leftovers once the tags are gone: lone list bullets, empty comments and empty code fences.
_EMPTY_BULLET_RE = re.compile(r"^[ \t]*[-*\u2022][ \t]*$", re.MULTILINE)
_EMPTY_COMMENT_RE = re.compile(r"<!--\s*-->")
_EMPTY_FENCE_RE = re.compile(r"```[a-zA-Z]*\s*```")

_NUMBER_RE = re.compile(r"([-+]?)\s*(\d{1,3}(?:[,_ ]\d{3})+(?!\d)|\d+)")
_QUOTED_NAME_RE = re.compile(
    r"\s*[\"'\u201c\u201d\u201e\u00ab](?P<name>.+?)[\"'\u201c\u201d\u00bb]\s*(?:\|(?P<rest>.*))?$", re.DOTALL)
_QUOTES = "\"'\u201c\u201d\u201e\u00ab\u00bb"


def _number(value: str) -> Optional[int]:
    """First whole number in the text ("+25 XP", "x3", "1,000"), or None."""
    m = _NUMBER_RE.search(value.replace("\u2212", "-").replace("\u2013", "-"))
    if not m:
        return None
    number = int(re.sub(r"[,_ ]", "", m.group(2))[:12])
    return -number if m.group(1) == "-" else number


def _name_and_rest(body: str) -> tuple[str, str]:
    """Split off the first field; pipes inside its quotes belong to the name."""
    m = _QUOTED_NAME_RE.match(body)
    if m:
        return " ".join(m.group("name").split()), m.group("rest") or ""
    name, _, rest = body.partition("|")
    return " ".join(name.strip().strip(_QUOTES).split()), rest


def _choice(value: str, allowed: tuple[str, ...], default: str) -> str:
    """A known value, tolerating case, quotes and a plural s; otherwise the default."""
    key = value.strip().strip(_QUOTES).strip().lower()
    if key in allowed:
        return key
    return key[:-1] if key.endswith("s") and key[:-1] in allowed else default


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] in _QUOTES and value[-1] in _QUOTES:
        value = value[1:-1].strip()
    return value


def _parse_op(tag: str, body: str) -> Optional[dict]:
    """One operation, or None if the tag is malformed."""
    if tag in ("XP", "GOLD"):
        amount = _number(body)
        if not amount:
            return None
        limit = MAX_XP_AWARD if tag == "XP" else MAX_SILVER
        return {"op": "xp" if tag == "XP" else "silver", "amount": min(max(amount, -limit), limit)}

    name, rest = _name_and_rest(body)
    if not name:
        return None
    if tag == "CLUE":
        kind, _, content = rest.partition("|")  # the content itself may contain pipes
        if not content.strip() and not _choice(kind, CLUE_TYPES, ""):
            kind, content = "", kind  # the model left out the type
        return {"op": "clue", "title": name[:MAX_TITLE_LENGTH], "type": _choice(kind, CLUE_TYPES, "clue"),
                "content": _unquote(content)[:MAX_CONTENT_LENGTH]}

    parts = [p.strip() for p in rest.split("|")]
    qty_text = parts[0] if tag == "ITEMUSE" else (parts[1] if len(parts) > 1 else "")
    qty = _number(qty_text) if qty_text else 1
    if qty is None:
        qty = 1
    if qty <= 0:
        return None
    op = {"name": name[:MAX_NAME_LENGTH], "qty": min(qty, MAX_QTY)}
    if tag == "ITEMUSE":
        return {"op": "item_use", **op}
    tail = parts[2:]
    owner = _unquote(tail.pop()) if len(tail) >= 2 else ""
    return {"op": "item_add", **op, "category": _choice(parts[0], ITEM_CATEGORIES, "misc"),
            "notes": _unquote(" | ".join(tail))[:MAX_NOTES_LENGTH], "owner": owner}


def parse_campaign_tags(text: str) -> tuple[str, list[dict]]:
    """Return (clean_text, operations in order), with every campaign tag stripped.

    Malformed tags are logged and skipped, but still removed from the text.
    """
    text = text or ""
    ops: list[dict] = []
    for match in CAMPAIGN_TAG_RE.finditer(text):
        tag = re.sub(r"[_ -]", "", match.group("tag") or match.group("ctag")).upper()
        op = _parse_op(tag, match.group("body") or match.group("cbody") or "")
        if op:
            ops.append(op)
        else:
            logger.warning("Ignoring malformed campaign tag: %r", match.group(0)[:200])
    clean = CAMPAIGN_TAG_RE.sub("", text)
    clean, unclosed = _UNCLOSED_RE.subn("", clean)
    if unclosed:
        logger.warning("Removed %d unclosed campaign tag(s)", unclosed)
    if clean == text:
        return text.strip(), ops
    for leftover in (_EMPTY_COMMENT_RE, _EMPTY_FENCE_RE, _EMPTY_BULLET_RE):
        clean = leftover.sub("", clean)
    clean = re.sub(r"[ \t]+$", "", clean, flags=re.MULTILINE)
    return re.sub(r"\n{3,}", "\n\n", clean).strip(), ops
