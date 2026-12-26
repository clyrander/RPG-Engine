from __future__ import annotations

import io
import json
import zipfile

import pytest
from pydantic import ValidationError

from app.db.campaign_db import campaign_db_path, migrate_campaign
from app.db.connection import open_db, transaction, utc_now
from app.db.migrations import CAMPAIGN_MIGRATIONS, migrate, schema_version
from app.errors import Conflict
from app.schemas.state import StateChanges
from app.services import state_service


@pytest.fixture
def conn(tmp_path):
    path = tmp_path / "campaign.db"
    migrate_campaign(path, create=True)
    with open_db(path) as connection:
        yield connection


def play(conn, **changes) -> int:
    """Save a completed turn the way the turn service will."""
    with transaction(conn):
        number = conn.execute("SELECT COUNT(*) FROM turns").fetchone()[0]
        turn_id = conn.execute(
            """
            INSERT INTO turns (client_turn_id, status, player_text, created_at)
            VALUES (?, 'complete', 'hi', ?)
            """,
            (f"turn-{number}", utc_now()),
        ).lastrowid
        state_service.save_snapshot(conn, turn_id)
        state_service.apply_changes(conn, turn_id, StateChanges.model_validate(changes))
        state_service.save_outcome(conn, turn_id)
    return turn_id


def held(conn):
    return {item.name: item.quantity for item in state_service.read_state(conn).items}


def make_v1(path):
    migrate(path, CAMPAIGN_MIGRATIONS[:1], create=True)
    with open_db(path) as connection:
        connection.execute("INSERT INTO campaign_meta VALUES ('note', 'hej')")


def assert_upgraded(path):
    with open_db(path) as connection:
        assert schema_version(connection) == len(CAMPAIGN_MIGRATIONS)
        assert connection.execute("SELECT value FROM campaign_meta").fetchone()[0] == "hej"
        assert state_service.read_state(connection).total_cp == 0


def test_v1_campaign_is_upgraded_with_its_data(tmp_path):
    path = tmp_path / "campaign.db"
    make_v1(path)
    migrate_campaign(path)
    assert_upgraded(path)


def test_v1_export_can_still_be_imported(client, settings, tmp_path):
    path = tmp_path / "old.db"
    make_v1(path)
    manifest = {
        "slug": "old",
        "display_name": "Old",
        "exported_at": utc_now(),
        "schema_version": 1,
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.write(path, "campaign.db")
    response = client.post("/api/campaigns/import", content=buffer.getvalue())
    assert response.status_code == 201, response.text
    assert_upgraded(campaign_db_path(settings, "old"))


def test_currency_is_converted_and_stops_at_zero(conn):
    play(conn, currency_delta={"pp": 1, "gp": 2, "sp": 3, "cp": 4})
    assert state_service.read_state(conn).total_cp == 1234
    play(conn, currency_delta={"gp": -500})
    assert state_service.read_state(conn).total_cp == 0


def test_items_stack_and_are_removed(conn):
    play(conn, add_items=["Ångbåt", {"name": "Arrow", "quantity": 20, "note": "Silver"}])
    play(conn, add_items=[{"name": "  ÅNGBÅT ", "quantity": 2}], remove_items=["arrow"])
    assert held(conn) == {"Ångbåt": 3, "Arrow": 19}
    assert state_service.read_state(conn).items[1].note == "Silver"
    play(conn, remove_items=[{"name": "arrow", "quantity": 99}, "Unknown"])
    assert held(conn) == {"Ångbåt": 3}
    play(conn, add_items=["Potion"], remove_items=["Potion"])
    assert held(conn) == {"Ångbåt": 3}


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        (
            {"currency_delta": {"gp": -5}},
            ["The party could not afford 5g: it only had 2g"],
        ),
        ({"remove_items": ["Lantern"]}, ["The party has no Lantern"]),
        (
            {"remove_items": [{"name": "arrow", "quantity": 5}]},
            ["The party only had 3 x Arrow, not 5"],
        ),
        # The second one asks for what the first has used up.
        (
            {"remove_items": [{"name": "Arrow", "quantity": 3}, "Arrow"]},
            ["The party has no Arrow"],
        ),
        # Exactly enough, and something gained and used in the same turn.
        (
            {
                "currency_delta": {"gp": -2},
                "add_items": ["Potion"],
                "remove_items": ["Potion", {"name": "Arrow", "quantity": 3}],
            },
            [],
        ),
    ],
)
def test_the_player_is_told_what_the_party_lacked(conn, changes, expected):
    turn_id = play(
        conn, currency_delta={"gp": 2}, add_items=[{"name": "Arrow", "quantity": 3}]
    )
    with transaction(conn):
        notes = state_service.apply_changes(
            conn, turn_id, StateChanges.model_validate(changes)
        )
    assert notes == expected


def test_names_match_across_unicode_forms():
    assert state_service.name_key("A\u030angbåt") == state_service.name_key("ångbåt")


def test_npc_notes_are_kept_and_the_old_disposition_is_ignored(conn):
    play(conn, npc_updates=[{"name": "Örjan", "note": "Smith"}])
    play(conn, npc_updates=[{"name": "örjan", "disposition_delta": 90}])
    state = state_service.read_state(conn)
    (npc,) = state.npcs
    assert (npc.name, npc.disposition, npc.note) == ("Örjan", 0, "Smith")
    assert state.relationships == []


def test_null_means_no_change_and_unknown_ambience_is_ignored(conn):
    play(conn, in_combat=True, ambience="dungeon")
    nulls = dict.fromkeys(set(StateChanges.model_fields) - {"ambience"})
    play(conn, ambience="disco", **nulls)
    state = state_service.read_state(conn)
    assert (state.in_combat, state.ambience) == (True, "dungeon")
    play(conn, in_combat=False)
    assert state_service.read_state(conn).in_combat is False


@pytest.mark.parametrize(
    "changes",
    [
        {"currency_delta": {"gp": 10**30}},
        {"add_items": [{"name": "Rope", "quantity": -1}]},
        {"add_items": [" "]},
        {"npc_updates": [{"note": "Smith"}]},
    ],
)
def test_invalid_changes_are_rejected(changes):
    with pytest.raises(ValidationError):
        StateChanges.model_validate(changes)


def test_rollback_returns_exactly_the_previous_state(conn):
    play(
        conn,
        currency_delta={"gp": 5},
        add_items=["Rope", "Torch"],
        journal_entry="Arrived",
        npc_updates=[{"name": "Mira"}],
        relationship_updates=[{"name": "Mira", "delta": 1, "event": "Laughed"}],
        ambience="tavern",
    )
    before = state_service.read_state(conn)
    turn_id = play(
        conn,
        currency_delta={"gp": -3},
        add_items=["Sword"],
        remove_items=["Rope"],
        journal_entry="Fought",
        npc_updates=[{"name": "Mira", "note": "Angry"}, {"name": "Bo"}],
        relationship_updates=[{"name": "Mira", "delta": -4, "kind": "major", "event": "Lied"}],
        in_combat=True,
        ambience="combat",
    )
    assert state_service.read_state(conn) != before
    with transaction(conn):
        state_service.roll_back(conn, turn_id)
    assert state_service.read_state(conn) == before


def test_only_the_latest_completed_turn_can_be_rolled_back(conn):
    first, second = play(conn), play(conn)
    with pytest.raises(Conflict, match="latest"), transaction(conn):
        state_service.roll_back(conn, first)
    # A failed turn changed nothing, so it does not block the one before it.
    conn.execute(
        """
        INSERT INTO turns (client_turn_id, status, player_text, created_at)
        VALUES ('failed', 'failed', 'hi', '')
        """
    )
    with transaction(conn):
        state_service.roll_back(conn, second)


@pytest.mark.parametrize(
    ("column", "damage"),
    [
        ("state_before", "duplicate"),
        ("state_before", "too_large"),
        ("state_before", "not_json"),
        ("state_after", "not_json"),
    ],
)
def test_damaged_snapshot_changes_nothing(conn, column, damage):
    play(conn, add_items=["Rope"], journal_entry="Arrived")
    turn_id = play(conn, add_items=["Torch"], journal_entry="Found a torch")
    raw = conn.execute(f"SELECT {column} FROM turns WHERE id = ?", (turn_id,)).fetchone()[0]
    state = json.loads(raw)
    if damage == "duplicate":
        state["items"] *= 2
    elif damage == "too_large":
        state["items"][0]["quantity"] = 10**30
    broken = "nonsense" if damage == "not_json" else json.dumps(state)
    conn.execute(f"UPDATE turns SET {column} = ? WHERE id = ?", (broken, turn_id))

    before = state_service.read_state(conn)
    with pytest.raises(Conflict, match="damaged"), transaction(conn):
        state_service.roll_back(conn, turn_id)
    assert state_service.read_state(conn) == before


def test_only_recent_snapshots_are_kept(conn):
    turns = [play(conn) for _ in range(state_service.SNAPSHOTS_KEPT + 3)]
    for column in ("state_before", "state_after"):
        rows = conn.execute(f"SELECT id FROM turns WHERE {column} IS NOT NULL ORDER BY id")
        assert [row["id"] for row in rows] == turns[3:]


def test_missing_state_row_from_an_import_is_recreated(conn):
    conn.execute("DELETE FROM campaign_state")
    play(conn, currency_delta={"cp": 7})
    assert state_service.read_state(conn).total_cp == 7
