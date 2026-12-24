"""Character sheets in a campaign's database.

Functions that write must run inside the caller's transaction().
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable

from app.schemas.character import Character
from app.services.names import name_key

COLUMNS = tuple(Character.model_fields)
JSON_COLUMNS = frozenset(
    {
        "abilities",
        "skill_proficiencies",
        "expertise",
        "save_proficiencies",
        "unlocked_features",
        "spells",
        "spell_slots_used",
        "level_choices",
    }
)


def _from_row(row: sqlite3.Row) -> Character:
    return Character(
        **{
            column: json.loads(row[column]) if column in JSON_COLUMNS else row[column]
            for column in COLUMNS
        }
    )


def _to_row(character: Character) -> dict[str, object]:
    values = character.model_dump(mode="json")
    for column in JSON_COLUMNS:
        values[column] = json.dumps(values[column], ensure_ascii=False)
    return {**values, "name_key": name_key(character.name)}


def read_all(conn: sqlite3.Connection) -> list[Character]:
    return [_from_row(row) for row in conn.execute("SELECT * FROM characters ORDER BY id")]


def replace_all(conn: sqlite3.Connection, characters: Iterable[Character]) -> None:
    """Make these the only characters, keeping their ids."""
    conn.execute("DELETE FROM characters")
    columns = (*COLUMNS, "name_key")
    conn.executemany(
        f"""
        INSERT INTO characters ({", ".join(columns)})
        VALUES ({", ".join(f":{column}" for column in columns)})
        """,
        [_to_row(character) for character in characters],
    )


def check_all(conn: sqlite3.Connection) -> None:
    """Raise ValueError if an imported database holds an invalid character."""
    for row in conn.execute("SELECT * FROM characters"):
        try:
            character = _from_row(row)
        except RecursionError as exc:
            raise ValueError("A character is nested too deeply") from exc
        # A wrong key would allow two characters with the same name.
        if row["name_key"] != name_key(character.name):
            raise ValueError("A character has the wrong name key")
