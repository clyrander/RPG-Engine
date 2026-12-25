from __future__ import annotations

import json

import pytest

from app.services import rules_engine as rules

ABILITIES = {"STR": 8, "DEX": 14, "CON": 14, "INT": 16, "WIS": 12, "CHA": 18}


@pytest.mark.parametrize(
    ("class_name", "level", "feature", "expected"),
    [
        ("Barbarian", 1, "Rage", (2, 1)),
        ("Barbarian", 17, "Rage", (6, 1)),
        ("Bard", 4, "Bardic Inspiration", (4, 0)),
        ("Bard", 5, "Bardic Inspiration", (4, 4)),
        ("Cleric", 18, "Channel Divinity", (4, 1)),
        ("Druid", 6, "Wild Shape", (3, 1)),
        ("Fighter", 17, "Action Surge", (2, 2)),
        ("Fighter", 13, "Indomitable", (2, 0)),
        ("Monk", 7, "Monk's Focus", (7, 7)),
        ("Paladin", 20, "Lay On Hands", (100, 0)),
        ("Ranger", 10, "Tireless", (1, 0)),
        ("Sorcerer", 2, "Font of Magic", (2, 0)),
    ],
)
def test_uses_follow_the_srd(class_name, level, feature, expected):
    features = rules.class_features(class_name, level)
    uses = rules.feature_uses(class_name, level, ABILITIES, features)[feature]
    assert (uses.max, uses.short_rest) == expected


def test_every_limited_feature_belongs_to_its_class():
    for name, entry in rules.CLASSES.items():
        gained = set(rules.class_features(name, 20))
        for subclass in entry["subclasses"]:
            gained |= set(rules.class_features(name, 20, subclass))
        assert entry["uses"].keys() == rules.feature_uses(name, 20, ABILITIES, gained).keys()


def test_features_the_character_lacks_have_no_uses():
    assert rules.feature_uses("Barbarian", 5, ABILITIES, ["Danger Sense"]) == {}


@pytest.fixture
def barbarian(call):
    body = {"name": "Mira", "class_name": "Barbarian", "abilities": ABILITIES}
    return call("POST", "/characters", body, status=201)


def test_uses_are_counted_and_shown_to_the_dungeon_master(game, call, barbarian):
    assert barbarian["feature_uses"] == {"Rage": {"current": 2, "max": 2}}
    use = {"character": "mira", "feature": "rage"}
    game.answer("Roar!", features_used=[use, use, use, use | {"feature": "Danger Sense"}])
    turn = game.play().json()
    assert [m["text"] for m in turn["messages"]] == ["Roar!", "Mira has no Rage left"]
    game.answer("Quiet.")
    game.play("turn-0002")
    sheet = next(line for line in game.prompt().splitlines() if line.startswith("{"))
    assert json.loads(sheet)["feature_uses"] == {"Rage": "0/2"}
    call("POST", "/turns/turn-0002/undo", {}, status=204)
    call("POST", "/turns/turn-0001/undo", {}, status=204)
    assert call("GET", "/state")["characters"][0]["features_used"] == {}


def test_the_player_can_edit_uses_within_limits(call, barbarian):
    path = f"/characters/{barbarian['id']}"
    edited = call("PATCH", path, {"features_used": {"Rage": 1}})
    assert edited["feature_uses"]["Rage"]["current"] == 1
    for used in ({"Rage": 3}, {"Second Wind": 1}):
        call("PATCH", path, {"features_used": used}, status=422)
