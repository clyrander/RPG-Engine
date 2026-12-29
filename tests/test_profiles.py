"""Species, backstories, starting dispositions and starting gold (migration v14)."""

from __future__ import annotations

import io
import json
import zipfile

import pytest

from app.db.campaign_db import campaign_db_path, migrate_campaign
from app.db.connection import open_db, utc_now
from app.db.migrations import CAMPAIGN_MIGRATIONS, migrate, schema_version
from app.schemas.character import PROFILE_FIELDS
from app.services import character_service, prompt_service
from app.services import rules_engine as rules

ABILITIES = {"STR": 8, "DEX": 14, "CON": 13, "INT": 10, "WIS": 12, "CHA": 15}
PROFILE = {
    "species": "Elf",
    "languages": "Common, Elvish",
    "backstory": "Raised by lighthouse keepers",
    "personality": "Dry wit",
    "secrets": "Sank the Gull",
    "starting_disposition": "friendly",
    "romanceable": True,
    "lora_name": "party/elara_v1.safetensors",
    "lora_trigger": "elara_char",
    "lora_weight": 0.65,
}


@pytest.fixture
def create(call):
    def send(name="Mira", *, status=201, **changes):
        body = {"name": name, "class_name": "Bard", "abilities": ABILITIES} | changes
        return call("POST", "/characters", body, status=status)

    return send


@pytest.fixture
def scores(call):
    return lambda: {item["name"]: item["score"] for item in call("GET", "/state")["relationships"]}


def system_prompt(game) -> str:
    return json.loads(game.provider.requests[-1].content)["messages"][0]["content"]


# --- Species -----------------------------------------------------------------


def test_every_species_is_complete():
    assert len(rules.SPECIES) == 9
    for name, entry in rules.SPECIES.items():
        assert entry["traits"] and entry["speed"] in (30, 35), name
        assert entry["languages"][0] == "Common", name
        assert set(entry.get("extra_skill", [])) <= set(rules.SKILLS), name


def test_species_brings_its_traits(create):
    assert "Fey Ancestry" in create(species="Elf")["species_traits"]
    own = create("Bo", species=" Moth folk ")
    assert (own["species"], own["species_traits"]) == ("Moth folk", [])


# --- Storage -----------------------------------------------------------------


def test_profiles_are_stored_edited_and_exported(game, call, create):
    mira = create(role="companion", **PROFILE)
    assert mira.items() >= PROFILE.items()
    changed = call("PATCH", f"/characters/{mira['id']}", {"secrets": "", "romanceable": False})
    assert (changed["secrets"], changed["romanceable"]) == ("", False)
    exported = game.client.get(f"/api/campaigns/{game.slug}/export").content
    copy = game.client.post("/api/campaigns/import", content=exported).json()["slug"]
    state = game.client.get(f"/api/campaigns/{copy}/state").json()
    assert state["characters"] == [changed]


@pytest.mark.parametrize(
    "changes",
    [
        {"starting_disposition": "smitten"},
        {"romanceable": None},
        {"backstory": "x" * 2001},
        {"species": "x" * 121},
        {"lora_name": "elara.ckpt"},
        {"lora_name": "../elara.safetensors"},
        {"lora_name": "/loras/elara.safetensors"},
        {"lora_name": "C:\\elara.safetensors"},
        {"lora_trigger": "elara\nchar"},
        {"lora_weight": 2.5},
        {"lora_weight": None},
    ],
)
def test_invalid_profiles_are_refused(call, create, changes):
    create(status=422, **changes)
    assert call("GET", "/state")["characters"] == []


@pytest.fixture
def v13(tmp_path, game, create, settings):
    """A campaign from before profiles, with one character."""
    create()
    with open_db(campaign_db_path(settings, game.slug)) as conn:
        row = dict(conn.execute("SELECT * FROM characters").fetchone())
    row = {name: value for name, value in row.items() if name not in PROFILE_FIELDS}
    path = tmp_path / "old.db"
    migrate(path, CAMPAIGN_MIGRATIONS[:13], create=True)
    with open_db(path) as conn:
        conn.execute("UPDATE campaign_state SET total_cp = 7")
        conn.execute(
            f"INSERT INTO characters ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
            tuple(row.values()),
        )
    return path


def assert_upgraded(path):
    with open_db(path) as conn:
        assert schema_version(conn) == len(CAMPAIGN_MIGRATIONS)
        (mira,) = character_service.read_all(conn)
        # Starting gold is only for new characters.
        assert conn.execute("SELECT total_cp FROM campaign_state").fetchone()[0] == 7
    assert (mira.name, mira.species, mira.backstory) == ("Mira", "", "")
    assert (mira.starting_disposition, mira.romanceable) == ("neutral", False)


def test_v13_campaign_is_upgraded(v13):
    migrate_campaign(v13)
    assert_upgraded(v13)


def test_v13_export_can_still_be_imported(client, settings, v13):
    manifest = {
        "slug": "old",
        "display_name": "Old",
        "exported_at": utc_now(),
        "schema_version": 13,
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.write(v13, "campaign.db")
    response = client.post("/api/campaigns/import", content=buffer.getvalue())
    assert response.status_code == 201, response.text
    assert_upgraded(campaign_db_path(settings, "old"))


def test_undo_leaves_profiles_alone(game, call, create):
    mira = create()
    game.answer("Ouch.", hp_changes=[{"character": "Mira", "type": "damage", "amount": 2}])
    game.play()
    call("PATCH", f"/characters/{mira['id']}", PROFILE)
    assert call("GET", "/state")["undo"]["warning"] is None
    call("POST", "/turns/turn-0001/undo", {}, status=204)
    (after,) = call("GET", "/state")["characters"]
    assert after["hp_current"] == after["hp_max"]
    assert after.items() >= PROFILE.items()


# --- The prompt --------------------------------------------------------------


def test_profiles_are_in_the_part_of_the_prompt_that_stays_the_same(game, create):
    create("Örjan", secrets="Heir to the throne")
    create(role="companion", **PROFILE)
    changes = {
        "hp_changes": [{"character": "Mira", "type": "damage", "amount": 2}],
        "relationship_updates": [{"name": "Mira", "delta": -2, "event": "Was hurt"}],
        "currency_delta": {"gp": 3},
        "xp_award": 50,
        "in_combat": True,
    }
    game.answer("Ouch.", **changes)
    game.play()
    first = system_prompt(game)
    game.play("turn-0002")
    assert system_prompt(game) == first
    assert "only when they are relevant" in first
    hero, mira = [json.loads(line) for line in first.splitlines() if line.startswith('{"name"')]
    assert hero == {"name": "Örjan", "role": "pc", "secrets_and_goals": "Heir to the throne"}
    assert (mira["starting_disposition"], mira["romanceable"]) == ("friendly", True)
    assert "Fey Ancestry" in mira["species_traits"]
    assert "Sank the Gull" not in game.prompt() and "Heir" not in game.prompt()


def test_only_companions_are_romanceable_and_empty_profiles_are_left_out(game, create):
    create(role="npc", romanceable=True, starting_disposition="hostile")
    game.play()
    assert "Character profiles" not in system_prompt(game)


def test_long_profiles_are_shortened_alike(game, create):
    texts = {name: "x" * 2000 for name in ("backstory", "personality", "secrets")}
    for number in range(8):
        create(f"Hero {number}", **texts)
    game.play()
    prompt = system_prompt(game)
    assert all(f"Hero {number}" in prompt for number in range(8))
    assert prompt.count("x" * 1000) == 24
    assert prompt.count("x") < prompt_service.MAX_PROFILES + 100


def test_a_lora_is_optional_and_can_be_removed(call, create):
    mira = create()
    assert (mira["lora_name"], mira["lora_trigger"], mira["lora_weight"]) == (None, None, 0.8)
    path = f"/characters/{mira['id']}"
    call("PATCH", path, {"lora_name": "elara.safetensors", "lora_trigger": "elara_char"})
    changed = call("PATCH", path, {"lora_name": " ", "lora_trigger": None})
    assert (changed["lora_name"], changed["lora_trigger"]) == (None, None)


# --- Starting disposition ----------------------------------------------------


def test_companions_start_with_their_disposition(create, scores):
    create(role="companion", starting_disposition="friendly")
    create("Bo", role="companion")
    create("Baron", role="npc", starting_disposition="hostile")
    assert scores() == {"Mira": 4}


def test_disposition_can_be_changed_until_the_story_begins(game, call, create, scores):
    path = f"/characters/{create(role='companion', starting_disposition='wary')['id']}"
    call("PATCH", path, {"starting_disposition": "allied"})
    assert scores() == {"Mira": 8}
    game.play()
    call("PATCH", path, {"starting_disposition": "hostile"})
    assert scores() == {"Mira": 8}


def test_becoming_a_companion_brings_the_disposition(call, create, scores):
    mira = create(role="npc", starting_disposition="wary")
    call("PATCH", f"/characters/{mira['id']}", {"role": "companion"})
    assert scores() == {"Mira": -4}


# --- Starting gold -----------------------------------------------------------


def test_player_characters_bring_gold_before_the_story_begins(game, call, create):
    create(role="companion")
    assert call("GET", "/state")["coins"]["total_cp"] == 0
    create("Örjan")
    create("Ada")
    assert call("GET", "/state")["coins"]["total_cp"] == 3000
    game.play()
    create("Late")
    assert call("GET", "/state")["coins"]["total_cp"] == 3000


def test_the_wizard_gives_gold(client):
    hero = {"name": "Örjan", "class_name": "Bard", "abilities": ABILITIES}
    body = {"display_name": "New", "characters": [hero, hero | {"name": "Bo", "role": "companion"}]}
    slug = client.post("/api/campaigns", json=body).json()["slug"]
    assert client.get(f"/api/campaigns/{slug}/state").json()["coins"]["total_cp"] == 1500
