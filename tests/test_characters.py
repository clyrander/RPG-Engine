from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from app.db.campaign_db import campaign_db_path, migrate_campaign
from app.db.connection import open_db, transaction, utc_now
from app.db.migrations import CAMPAIGN_MIGRATIONS, migrate, schema_version
from app.errors import Conflict
from app.schemas.character import Character
from app.services import character_service, state_service

SHEET = {
    "id": 3,
    "name": "Örjan",
    "role": "pc",
    "class_name": "Bard",
    "subclass": "College of Lore",
    "level": 4,
    "xp": 2700,
    "hp_current": 20,
    "hp_max": 27,
    "hit_dice_remaining": 2,
    "abilities": {"STR": 8, "DEX": 14, "CON": 13, "INT": 10, "WIS": 12, "CHA": 18},
    "skill_proficiencies": ["Stealth", "Persuasion"],
    "expertise": ["Persuasion"],
    "save_proficiencies": ["DEX", "CHA"],
    "unlocked_features": ["Bardic Inspiration"],
    "spells": [{"name": "Light", "level": 0}, {"name": "Ångans sång", "level": 2}],
    "spell_slots_used": {"1": 3},
    "level_choices": [
        {"level": 4, "feat": "Ability Score Improvement", "increases": {"CHA": 2}}
    ],
    "visual_prompt": "red hair",
    "avatar_path": "avatars/orjan.png",
    "trust_note": "Loyal",
}


def sheet(**changes) -> Character:
    return Character.model_validate(SHEET | changes)


def save(conn, *characters):
    with transaction(conn):
        character_service.replace_all(conn, characters)


def insert_turn(conn, state_before=None) -> int:
    return conn.execute(
        """
        INSERT INTO turns (client_turn_id, status, player_text, state_before, created_at)
        VALUES ('turn-0001', 'complete', 'hi', ?, ?)
        """,
        (state_before, utc_now()),
    ).lastrowid


@pytest.fixture
def conn(tmp_path):
    path = tmp_path / "campaign.db"
    migrate_campaign(path, create=True)
    with open_db(path) as connection:
        yield connection


def test_characters_are_stored_unchanged(conn):
    characters = [sheet(), sheet(id=7, name="Mira", role="npc", subclass=None, avatar_path=None)]
    save(conn, *characters)
    assert character_service.read_all(conn) == characters
    assert characters[0].spell_slots_used == {1: 3}
    character_service.check_all(conn)


@pytest.mark.parametrize(
    "changes",
    [
        {"name": " "},
        {"role": "boss"},
        {"class_name": "Jester"},
        {"level": 21},
        {"xp": -1},
        {"hp_current": 28},
        {"hit_dice_remaining": 5},
        {"abilities": {"STR": 10}},
        {"abilities": SHEET["abilities"] | {"STR": 31}},
        {"abilities": SHEET["abilities"] | {"LUCK": 10}},
        {"skill_proficiencies": ["Juggling"], "expertise": []},
        {"skill_proficiencies": ["Stealth", "Stealth"], "expertise": []},
        {"expertise": ["Arcana"]},
        {"save_proficiencies": ["DEX", "DEX"]},
        {"spells": [{"name": "Wish", "level": 10}]},
        {"spell_slots_used": {"0": 1}},
        {"spell_slots_used": {"1": -1}},
        {"avatar_path": "../orjan.png"},
        {"avatar_path": "/etc/orjan.png"},
        {"avatar_path": "orjan.svg"},
        {"avatar_path": "orjan.png\n"},
    ],
)
def test_invalid_sheets_are_rejected(changes):
    with pytest.raises(ValidationError):
        sheet(**changes)


# --- Migration and snapshots -------------------------------------------------


def test_v2_campaign_is_upgraded_and_old_snapshots_keep_characters(tmp_path):
    path = tmp_path / "campaign.db"
    migrate(path, CAMPAIGN_MIGRATIONS[:2], create=True)
    old = {"total_cp": 5, "in_combat": False, "ambience": None}
    old |= {"items": [], "npcs": [], "journal": []}
    with open_db(path) as conn:
        conn.execute("UPDATE campaign_state SET total_cp = 700")
        turn_id = insert_turn(conn, json.dumps(old))

    migrate_campaign(path)
    with open_db(path) as conn:
        assert schema_version(conn) == len(CAMPAIGN_MIGRATIONS)
        state = state_service.read_state(conn)
        assert (state.total_cp, state.characters) == (700, [])
        save(conn, sheet())
        with transaction(conn):
            state_service.roll_back(conn, turn_id, discard_edits=True)
        state = state_service.read_state(conn)
        assert (state.total_cp, state.characters) == (5, [sheet()])


@pytest.mark.parametrize("before", [[], [sheet()]])
def test_snapshots_restore_characters(conn, before):
    save(conn, *before)
    with transaction(conn):
        turn_id = insert_turn(conn)
        state_service.save_snapshot(conn, turn_id)
    save(conn, sheet(hp_current=1), sheet(id=9, name="Mira"))
    with transaction(conn):
        state_service.save_outcome(conn, turn_id)
        state_service.roll_back(conn, turn_id)
    assert character_service.read_all(conn) == before


@pytest.mark.parametrize("damage", ["invalid", "duplicate"])
def test_damaged_characters_in_a_snapshot_change_nothing(conn, damage):
    save(conn, sheet())
    state = state_service.read_state(conn).model_dump(mode="json")
    if damage == "invalid":
        state["characters"][0]["class_name"] = "Jester"
    else:
        state["characters"].append(state["characters"][0] | {"id": 4, "name": "ÖRJAN"})
    turn_id = insert_turn(conn, json.dumps(state))
    with pytest.raises(Conflict, match="damaged"), transaction(conn):
        state_service.roll_back(conn, turn_id, discard_edits=True)
    assert character_service.read_all(conn) == [sheet()]


# --- Export and import -------------------------------------------------------


def export_with(client, settings, sql=None) -> bytes:
    """Export a campaign with one character, after changing its database."""
    slug = client.post("/api/campaigns", json={"display_name": "Veleria"}).json()["slug"]
    with open_db(campaign_db_path(settings, slug)) as conn:
        save(conn, sheet())
        if sql:
            conn.execute(sql)
    return client.get(f"/api/campaigns/{slug}/export").content


def test_characters_survive_export_and_import(client, settings):
    content = export_with(client, settings)
    response = client.post("/api/campaigns/import", content=content)
    assert response.status_code == 201, response.text
    with open_db(campaign_db_path(settings, response.json()["slug"])) as conn:
        # The archive has no such file.
        assert character_service.read_all(conn) == [sheet(avatar_path=None)]


@pytest.mark.parametrize(
    "change",
    [
        "class_name = 'Jester'",
        "name_key = 'someone else'",
        "abilities = '{}'",
        "abilities = 'nonsense'",
        # Nested so deeply that the JSON parser gives up.
        "spells = replace(hex(zeroblob(200000)), '00', '[')",
        "expertise = '[\"Arcana\"]'",
        "avatar_path = '../../global.png'",
        "ac = 9000000000000000000",
    ],
)
def test_invalid_characters_are_not_imported(client, settings, change):
    content = export_with(client, settings, f"UPDATE characters SET {change}")
    response = client.post("/api/campaigns/import", content=content)
    assert response.status_code == 422, response.text
    assert "invalid character" in response.json()["error"]["message"]
    assert len(client.get("/api/campaigns").json()) == 1
    assert list(settings.tmp_dir.iterdir()) == []
