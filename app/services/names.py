"""Matching names of items, NPCs and characters."""

from __future__ import annotations

import unicodedata


def name_key(name: str) -> str:
    """Key for matching names. SQLite's NOCASE only folds ASCII, so not å, ä or ö."""
    folded = unicodedata.normalize("NFKC", name).casefold()
    return " ".join(unicodedata.normalize("NFKC", folded).split())
