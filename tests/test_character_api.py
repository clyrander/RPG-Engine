from __future__ import annotations

import pytest

ABILITIES = {"STR": 8, "DEX": 14, "CON": 13, "INT": 10, "WIS": 12, "CHA": 18}
BARD = {
    "name": " Örjan ",
    "class_name": "Bard",
    "subclass": "College of Lore",
    "level": 4,
    "abilities": ABILITIES,
    "skill_proficiencies": ["Stealth", "Persuasion"],
    "expertise": ["Persuasion"],
    "spells": [{"name": "Light", "level": 0}],
}


@pytest.fixture
def create(call):
    def send(*, status=201, **changes):
        return call("POST", "/characters", BARD | changes, status=status)

    return send


@pytest.fixture
def edit(call):
    def send(character, *, status=200, **changes):
        return call("PATCH", f"/characters/{character['id']}", changes, status=status)

    return send


def test_rules_are_served_to_signed_in_users(client):
    rules = client.get("/api/rules/dnd5e").json()
    assert len(rules["classes"]) == 12
    assert "Creative Commons" in rules["attribution"]
    client.cookies.clear()
    assert client.get("/api/rules/dnd5e").status_code == 401


def test_new_sheet_is_filled_in_by_the_rules(call, create):
    bard = create()
    assert (bard["name"], bard["role"], bard["xp"]) == ("Örjan", "pc", 2700)
    assert (bard["hp_current"], bard["hp_max"], bard["hit_dice_remaining"]) == (27, 27, 4)
    assert bard["save_proficiencies"] == ["DEX", "CHA"]
    assert {"Bardic Inspiration", "Cutting Words"} <= set(bard["unlocked_features"])
    assert bard["proficiency_bonus"] == 2
    assert bard["ability_modifiers"]["STR"] == -1
    skills, saves = bard["skills"], bard["saves"]
    assert (skills["Persuasion"], skills["Stealth"], skills["Arcana"]) == (8, 4, 0)
    assert (saves["CHA"], saves["STR"]) == (6, -1)
    assert bard["spell_slots"] == {"1": {"current": 4, "max": 4}, "2": {"current": 3, "max": 3}}
    assert (bard["spell_attack"], bard["spell_save_dc"]) == (6, 14)
    assert (bard["next_level_xp"], bard["can_level_up"]) == (6500, False)
    assert call("GET", "/state")["characters"] == [bard]


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({}, 12),
        ({"ac": None}, 12),
        ({"ac": 16}, 16),
        ({"class_name": "Barbarian"}, 13),
        ({"class_name": "Monk", "abilities": ABILITIES | {"WIS": 16}}, 15),
    ],
)
def test_armor_class_is_unarmored_unless_given(create, changes, expected):
    assert create(**changes)["ac"] == expected


def test_classes_without_spells_and_the_highest_level(create):
    fighter = create(class_name="Fighter", subclass="My own", level=20)
    assert (fighter["spell_slots"], fighter["spell_attack"]) == ({}, None)
    assert (fighter["next_level_xp"], fighter["can_level_up"]) == (None, False)
    assert fighter["subclass"] == "My own"


def test_characters_can_be_edited_and_deleted(call, create, edit):
    bard = create()
    edit(bard, hp_current=5, temp_hp=3, spell_slots_used={"1": 3})
    changed = edit(bard, xp=6500, name="örjan")
    assert (changed["name"], changed["hp_current"], changed["temp_hp"]) == ("örjan", 5, 3)
    assert changed["spell_slots"]["1"] == {"current": 1, "max": 4}
    assert changed["can_level_up"] is True
    assert call("GET", "/state")["characters"] == [changed]
    call("DELETE", f"/characters/{bard['id']}", status=204)
    assert call("GET", "/state")["characters"] == []


def test_hit_points_follow_constitution(create, edit):
    bard = create()
    edit(bard, hp_max=30, hp_current=10)
    tougher = edit(bard, abilities=ABILITIES | {"CON": 16})
    assert (tougher["hp_max"], tougher["hp_current"]) == (38, 18)
    weaker = edit(bard, abilities=ABILITIES)
    assert (weaker["hp_max"], weaker["hp_current"]) == (30, 18)
    edit(bard, hp_current=0)
    assert edit(bard, abilities=ABILITIES | {"CON": 16})["hp_current"] == 0
    chosen = edit(bard, abilities=ABILITIES, hp_max=12)
    assert chosen["hp_max"] == 12


def test_lower_maximum_also_lowers_current_hit_points(create, edit):
    changed = edit(create(), hp_max=9)
    assert (changed["hp_max"], changed["hp_current"]) == (9, 9)


def test_new_subclass_replaces_only_its_own_features(create, edit):
    bard = create()
    edit(bard, unlocked_features=[*bard["unlocked_features"], "Lucky charm"])
    features = edit(bard, subclass="My college")["unlocked_features"]
    assert "Cutting Words" not in features
    assert {"Bardic Inspiration", "Lucky charm"} <= set(features)
    restored = edit(bard, subclass="College of Lore")["unlocked_features"]
    assert sorted(restored) == sorted([*bard["unlocked_features"], "Lucky charm"])
    assert "Cutting Words" not in edit(bard, subclass=None)["unlocked_features"]


def test_two_characters_cannot_share_a_name(create, edit):
    create()
    mira = create(name="Mira")
    create(name="ÖRJAN", status=409)
    edit(mira, name="örjan", status=409)


@pytest.mark.parametrize(
    "changes",
    [
        {"name": " "},
        {"class_name": "Jester"},
        {"level": 21},
        {"abilities": {"STR": 10}},
        {"expertise": ["Arcana"]},
        {"hp_max": 500},
    ],
)
def test_invalid_characters_are_not_created(call, create, changes):
    create(status=422, **changes)
    assert call("GET", "/state")["characters"] == []


@pytest.mark.parametrize(
    "changes",
    [
        {"level": 5},
        {"class_name": "Wizard"},
        {"avatar_path": "x.png"},
        {"name": None},
        {"hp_current": 28},
        {"hit_dice_remaining": 5},
        {"skill_proficiencies": ["Stealth"]},
        {"spell_slots_used": {"1": 5}},
        {"spell_slots_used": {"3": 1}},
    ],
)
def test_invalid_edits_change_nothing(call, create, edit, changes):
    bard = create()
    edit(bard, status=422, **changes)
    assert call("GET", "/state")["characters"] == [bard]
