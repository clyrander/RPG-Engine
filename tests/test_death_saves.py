from __future__ import annotations

import io
import json
import sqlite3
import zipfile

import httpx
import pytest

from app.db.campaign_db import campaign_db_path, migrate_campaign
from app.db.connection import open_db, utc_now
from app.db.migrations import CAMPAIGN_MIGRATIONS, migrate, schema_version
from app.schemas.character import PROFILE_FIELDS
from app.services import character_service, turn_service

ABILITIES = {"STR": 8, "DEX": 14, "CON": 13, "INT": 10, "WIS": 12, "CHA": 18}
NEW_COLUMNS = ("death_save_successes", "death_save_failures")


@pytest.fixture
def db(game, settings):
    with open_db(campaign_db_path(settings, game.slug)) as conn:
        yield conn


@pytest.fixture
def create(call):
    """Create a level 4 bard with 27 hit points, then edit the sheet."""

    def send(name="Örjan", *, role="pc", **edits):
        body = {"name": name, "class_name": "Bard", "level": 4, "abilities": ABILITIES}
        hero = call("POST", "/characters", body | {"role": role}, status=201)
        return call("PATCH", f"/characters/{hero['id']}", edits) if edits else hero

    return send


@pytest.fixture
def dice(monkeypatch):
    """Choose the last rolls of the next turns' dice, which are used for death saves."""

    def choose(*last):
        pool = [11] * (turn_service.DICE_POOL_SIZE - len(last)) + list(last)
        monkeypatch.setattr(turn_service, "_roll_dice", lambda: list(pool))

    return choose


@pytest.fixture
def heroes(call):
    """Hit points, successes, failures and condition of everyone."""
    fields = ("hp_current", *NEW_COLUMNS, "condition")

    def read():
        return [
            tuple(hero[field] for field in fields)
            for hero in call("GET", "/state")["characters"]
        ]

    return read


def texts(turn):
    return [message["text"] for message in turn["messages"]]


def saves(successes, failures):
    return {
        "hp_current": 0,
        "death_save_successes": successes,
        "death_save_failures": failures,
    }


def hp(kind, amount, **more):
    return [{"character": "Örjan", "type": kind, "amount": amount, **more}]


# --- Saves made by a turn ----------------------------------------------------


@pytest.mark.parametrize(
    ("before", "roll", "after", "text"),
    [
        ((0, 0), 10, (0, 1, 0, "dying"), "10, success, dying (1/3 successes, 0/3 failures)"),
        ((0, 0), 9, (0, 0, 1, "dying"), "9, failure, dying (0/3 successes, 1/3 failures)"),
        ((0, 0), 1, (0, 0, 2, "dying"), "1, two failures, dying (0/3 successes, 2/3 failures)"),
        ((2, 2), 15, (0, 3, 0, "stable"), "15, success, stable"),
        ((2, 2), 5, (0, 2, 3, "dead"), "5, failure, dead"),
        ((2, 2), 20, (1, 0, 0, "up"), "20, success, back up with 1 HP"),
    ],
)
def test_a_turn_makes_the_save(game, create, dice, heroes, before, roll, after, text):
    create(**saves(*before))
    dice(roll)
    turn = game.play().json()
    assert texts(turn) == [f"Örjan, death save: {text}", "Fog rolls in."]
    assert turn["messages"][0]["type"] == "dice_check"
    assert heroes() == [after]
    # Resending the turn makes no second save.
    assert game.play().json() == turn
    assert heroes() == [after]


@pytest.mark.parametrize(
    ("role", "edits"),
    [("pc", {}), ("pc", saves(3, 0)), ("pc", saves(0, 3)), ("npc", {"hp_current": 0})],
)
def test_only_the_dying_make_saves(game, create, dice, heroes, role, edits):
    create(role=role, **edits)
    before = heroes()
    dice(1)
    assert texts(game.play().json()) == ["Fog rolls in."]
    assert heroes() == before


def test_saves_use_the_last_dice_and_the_dungeon_master_gets_the_rest(game, create, dice, heroes):
    create(hp_current=0)
    create("Mira", role="companion", hp_current=0)
    dice(4, 17)
    game.play()
    assert heroes() == [(0, 1, 0, "dying"), (0, 0, 1, "dying")]
    prompt = game.prompt()
    assert f"D20 ROLLS FOR THIS TURN\n{', '.join(['11'] * 8)}\n" in prompt
    assert "ALREADY IN THE SHEETS\nÖrjan, death save: 17, success" in prompt
    sheets = [json.loads(line) for line in prompt.splitlines() if line.startswith("{")]
    assert [sheet["condition"] for sheet in sheets] == ["dying", "dying"]


def test_prompt_is_silent_about_saves_nobody_makes(game, create):
    create()
    game.play()
    assert "DEATH SAVES" not in game.prompt()
    assert '"condition"' not in game.prompt()


def test_more_dying_characters_than_dice(game, create, dice, heroes):
    for number in range(turn_service.DICE_POOL_SIZE + 1):
        create(f"Hero {number}", hp_current=0)
    dice()
    assert game.play().status_code == 200
    assert heroes() == [(0, 1, 0, "dying")] * 10 + [(0, 0, 0, "dying")]


def test_save_counts_when_the_answer_is_unreadable(game, create, dice, heroes):
    create(hp_current=0)
    dice(5)
    game.provider.reply = game.completion("Just prose")
    assert game.play().json()["parse_status"] == "raw_text"
    assert heroes() == [(0, 0, 1, "dying")]


def test_no_save_for_someone_healed_while_the_answer_is_written(game, call, create, dice, heroes):
    hero = create(hp_current=0)
    dice(1)

    def handle(_request):
        call("PATCH", f"/characters/{hero['id']}", {"hp_current": 5})
        return game.completion("Fog")

    game.provider.handle = handle
    assert texts(game.play().json()) == ["Fog"]
    assert heroes() == [(5, 0, 0, "up")]


# --- Damage, healing and help ------------------------------------------------


@pytest.mark.parametrize(
    ("edits", "roll", "changes", "after"),
    [
        # The first save comes the turn after going down.
        ({"hp_current": 5}, 1, {"hp_changes": hp("damage", 9)}, (0, 0, 0, "dying")),
        ({"hp_current": 5}, 1, {"hp_changes": hp("damage", 32)}, (0, 0, 3, "dead")),
        (saves(0, 0), 5, {"hp_changes": hp("damage", 3)}, (0, 0, 2, "dying")),
        (saves(0, 0), 5, {"hp_changes": hp("damage", 3, critical=True)}, (0, 0, 3, "dead")),
        (saves(3, 0), 5, {"hp_changes": hp("damage", 3)}, (0, 0, 1, "dying")),
        (saves(0, 0) | {"temp_hp": 5}, 12, {"hp_changes": hp("damage", 3)}, (0, 1, 0, "dying")),
        (saves(1, 2), 12, {"hp_changes": hp("healing", 4)}, (4, 0, 0, "up")),
        (saves(3, 0), 12, {"hp_changes": hp("healing", 4)}, (4, 0, 0, "up")),
        (saves(1, 1), 12, {"hp_changes": hp("temp_hp", 4)}, (0, 2, 1, "dying")),
        (saves(0, 1), 5, {"stabilized": ["örjan"]}, (0, 3, 0, "stable")),
        (saves(0, 1), 5, {"stabilized": [{"character": "Örjan"}]}, (0, 3, 0, "stable")),
        # The save was made first, and the dead stay dead.
        (saves(0, 2), 5, {"hp_changes": hp("healing", 4)}, (0, 0, 3, "dead")),
        (saves(0, 2), 5, {"stabilized": ["Örjan"]}, (0, 0, 3, "dead")),
        ({}, 5, {"stabilized": ["Örjan", "Goblin"]}, (27, 0, 0, "up")),
    ],
)
def test_changes_by_the_dungeon_master(game, create, dice, heroes, edits, roll, changes, after):
    create(**edits)
    dice(roll)
    game.answer("Hm.", **changes)
    assert game.play().json()["parse_status"] == "ok"
    assert heroes() == [after]


def test_the_player_is_told_what_happened(game, create):
    create(**saves(0, 3))
    game.answer("Hm.", hp_changes=hp("healing", 4))
    assert texts(game.play().json()) == ["Hm.", "Örjan is dead and cannot be healed"]


def test_npcs_go_down_without_saves(game, create, heroes):
    create(role="npc")
    game.answer("Hm.", hp_changes=hp("damage", 500))
    assert texts(game.play().json())[-1].endswith("0/27 HP, down")
    assert heroes() == [(0, 0, 0, "down")]


# --- Edits by the player -----------------------------------------------------


def test_edited_hit_points_reset_the_saves(call, create, heroes):
    hero = create(**saves(0, 3))
    assert heroes() == [(0, 0, 3, "dead")]
    call("PATCH", f"/characters/{hero['id']}", {"hp_current": 1})
    assert heroes() == [(1, 0, 0, "up")]


def test_becoming_an_npc_resets_the_saves(call, create, heroes):
    hero = create(**saves(1, 1))
    call("PATCH", f"/characters/{hero['id']}", {"role": "npc"})
    assert heroes() == [(0, 0, 0, "down")]


@pytest.mark.parametrize(
    "edits",
    [
        {"death_save_failures": 1},
        saves(0, 4),
        saves(-1, 0),
        saves(3, 3),
        saves(0, 1) | {"role": "npc"},
    ],
)
def test_impossible_saves_are_refused(call, create, edits):
    hero = create()
    call("PATCH", f"/characters/{hero['id']}", edits, status=422)
    assert call("GET", "/state")["characters"] == [hero]


def test_the_database_refuses_saves_above_0_hit_points(create, db):
    create()
    for column in NEW_COLUMNS:
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(f"UPDATE characters SET {column} = 1")


# --- Undo, regenerate and retry ----------------------------------------------


@pytest.mark.parametrize("roll", [1, 5, 15, 20])
def test_undo_takes_the_save_back(game, call, create, dice, heroes, roll):
    create(**saves(2, 2))
    before = heroes()
    dice(roll)
    game.play()
    assert heroes() != before
    call("POST", "/turns/turn-0001/undo", {}, status=204)
    assert heroes() == before


def test_regenerate_keeps_the_roll(game, call, create, dice, heroes):
    create(**saves(1, 1))
    dice(5)
    first = game.play().json()
    dice(20)
    second = call("POST", "/turns/turn-0001/regenerate", {"client_turn_id": "turn-0002"})
    assert texts(second) == texts(first)
    assert heroes() == [(0, 1, 2, "dying")]


def test_failed_turn_makes_no_save_and_its_retry_keeps_the_roll(game, create, dice, heroes):
    create(hp_current=0)
    dice(5)
    answer, game.provider.reply = game.provider.reply, httpx.Response(400)
    assert game.play().status_code == 502
    assert heroes() == [(0, 0, 0, "dying")]
    dice(20)
    game.provider.reply = answer
    game.play()
    assert heroes() == [(0, 0, 1, "dying")]


def test_snapshots_from_before_v6_can_be_restored(game, call, create, db, heroes):
    create(hp_current=5)
    game.answer("Ouch.", hp_changes=hp("damage", 9))
    game.play()
    for column in ("state_before", "state_after"):
        state = json.loads(db.execute(f"SELECT {column} FROM turns").fetchone()[0])
        for hero in state["characters"]:
            for name in NEW_COLUMNS:
                del hero[name]
        db.execute(f"UPDATE turns SET {column} = ?", (json.dumps(state),))
    call("POST", "/turns/turn-0001/undo", {}, status=204)
    assert heroes() == [(5, 0, 0, "up")]


# --- Migration, export and import --------------------------------------------


@pytest.fixture
def v5(tmp_path, create, db):
    """A campaign from before death saves, with one character at 0 hit points."""
    create(hp_current=0)
    row = dict(db.execute("SELECT * FROM characters").fetchone())
    newer = {*NEW_COLUMNS, "features_used", *PROFILE_FIELDS}
    row = {name: value for name, value in row.items() if name not in newer}
    path = tmp_path / "old.db"
    migrate(path, CAMPAIGN_MIGRATIONS[:5], create=True)
    with open_db(path) as conn:
        conn.execute(
            f"INSERT INTO characters ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
            tuple(row.values()),
        )
    return path


def assert_upgraded(path):
    with open_db(path) as conn:
        assert schema_version(conn) == len(CAMPAIGN_MIGRATIONS)
        (hero,) = character_service.read_all(conn)
    assert (hero.name, hero.hp_current) == ("Örjan", 0)
    assert (hero.death_save_successes, hero.death_save_failures) == (0, 0)


def test_v5_campaign_is_upgraded(v5):
    migrate_campaign(v5)
    assert_upgraded(v5)


def test_v5_export_can_still_be_imported(client, settings, v5):
    manifest = {
        "slug": "old",
        "display_name": "Old",
        "exported_at": utc_now(),
        "schema_version": 5,
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.write(v5, "campaign.db")
    response = client.post("/api/campaigns/import", content=buffer.getvalue())
    assert response.status_code == 201, response.text
    assert_upgraded(campaign_db_path(settings, "old"))


@pytest.fixture
def send_copy(game):
    """Export the campaign and import it again."""

    def send():
        exported = game.client.get(f"/api/campaigns/{game.slug}/export").content
        return game.client.post("/api/campaigns/import", content=exported)

    return send


def test_saves_survive_export_and_import(game, create, send_copy):
    hero = create(**saves(1, 2))
    copy = send_copy().json()["slug"]
    state = game.client.get(f"/api/campaigns/{copy}/state").json()
    assert state["characters"] == [hero]


@pytest.mark.parametrize(
    "change",
    [
        "death_save_successes = 3, death_save_failures = 3",
        "role = 'npc', death_save_failures = 1",
        "hp_current = 5, death_save_failures = 1",
        "death_save_failures = 4",
    ],
)
def test_impossible_saves_are_not_imported(create, db, send_copy, change):
    create(hp_current=0)
    db.execute("PRAGMA ignore_check_constraints = ON")
    db.execute(f"UPDATE characters SET {change}")
    assert send_copy().status_code == 422


# --- The combat display ------------------------------------------------------


def test_state_tells_whether_there_is_a_fight(game, call):
    assert call("GET", "/state")["in_combat"] is False
    game.answer("Roll initiative!", in_combat=True)
    game.play()
    assert call("GET", "/state")["in_combat"] is True
    call("POST", "/turns/turn-0001/undo", {}, status=204)
    assert call("GET", "/state")["in_combat"] is False
