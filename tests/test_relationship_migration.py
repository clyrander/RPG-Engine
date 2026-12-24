"""Migration v7, which turns the disposition of people into relationships."""

from __future__ import annotations

import io
import json
import zipfile

import pytest

from app.db.campaign_db import campaign_db_path, migrate_campaign
from app.db.connection import open_db, transaction, utc_now
from app.db.migrations import CAMPAIGN_MIGRATIONS, migrate
from app.services import relationship_service, state_service

DISPOSITIONS = {"Mira": 95, "Bo": -5, "Ylva": 4, "Örjan": -44, "Ada": 0, "Kim": 100, "Lo": 15}
BONDS = {"Mira": 10, "Bo": -1, "Örjan": -4, "Kim": 10, "Lo": 2}


@pytest.fixture
def v6(tmp_path):
    """A campaign from before relationships, with a turn that can be undone."""
    path = tmp_path / "old.db"
    migrate(path, CAMPAIGN_MIGRATIONS[:6], create=True)
    npcs = [
        {"id": number, "name": name, "name_key": name.casefold(), "disposition": value, "note": ""}
        for number, (name, value) in enumerate(DISPOSITIONS.items(), 1)
    ]
    after = {"items": [], "npcs": npcs, "journal": [], "characters": []}
    before = after | {"npcs": [npc | {"disposition": 20} for npc in npcs[:1]]}
    with open_db(path) as conn:
        conn.executemany(
            """
            INSERT INTO npcs (id, name, name_key, disposition, note)
            VALUES (:id, :name, :name_key, :disposition, :note)
            """,
            npcs,
        )
        conn.execute(
            """
            INSERT INTO turns (client_turn_id, status, player_text, state_before, state_after,
                               created_at)
            VALUES ('turn-0001', 'complete', 'hi', ?, ?, ?)
            """,
            (json.dumps(before), json.dumps(after), utc_now()),
        )
    return path


def bonds(conn):
    return {item.name: item.bond for item in relationship_service.read_all(conn)}


def test_dispositions_become_bonds_and_old_turns_can_be_undone(v6):
    migrate_campaign(v6)
    with open_db(v6) as conn:
        assert bonds(conn) == BONDS
        relationship_service.check_all(conn)
        # The upgrade itself does not count as an edit by the player.
        assert state_service.plan_rollback(conn, 1).edited == ()
        with transaction(conn):
            state_service.roll_back(conn, 1)
        assert bonds(conn) == {"Mira": 2}


def test_every_disposition_is_rounded_the_same_in_sql_and_python(tmp_path):
    path = tmp_path / "old.db"
    migrate(path, CAMPAIGN_MIGRATIONS[:6], create=True)
    rows = [(number, f"n{number}", number - 101) for number in range(1, 202)]
    with open_db(path) as conn:
        conn.executemany(
            "INSERT INTO npcs (id, name, name_key, disposition) VALUES (?, ?, ?, ?)",
            [(number, name, name, value) for number, name, value in rows],
        )
    migrate_campaign(path)
    made = [
        relationship_service.from_disposition(number, name, name, value)
        for number, name, value in rows
    ]
    with open_db(path) as conn:
        assert relationship_service.read_all(conn) == [item for item in made if item]


def test_v6_export_can_still_be_imported(client, settings, v6):
    manifest = {"slug": "old", "display_name": "Old", "exported_at": "", "schema_version": 6}
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.write(v6, "campaign.db")
    response = client.post("/api/campaigns/import", content=buffer.getvalue())
    assert response.status_code == 201, response.text
    assert response.json()["mature_turned_off"] is False
    with open_db(campaign_db_path(settings, "old")) as conn:
        assert bonds(conn) == BONDS
