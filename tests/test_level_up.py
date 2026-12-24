from __future__ import annotations

import pytest

from app.services import rules_engine as rules

ABILITIES = {"STR": 8, "DEX": 14, "CON": 13, "INT": 10, "WIS": 12, "CHA": 18}


@pytest.fixture
def create(call):
    def send(class_name="Bard", level=4, subclass="My own", abilities=ABILITIES):
        body = {"name": "Örjan", "class_name": class_name, "level": level}
        body |= {"subclass": subclass, "abilities": abilities}
        return call("POST", "/characters", body, status=201)

    return send


@pytest.fixture
def options(call):
    def send(hero, *, status=200):
        return call("GET", f"/characters/{hero['id']}/level-up", status=status)

    return send


@pytest.fixture
def level_up(call):
    def send(hero, to_level, *, status=200, **choices):
        body = {"to_level": to_level, **choices}
        return call("POST", f"/characters/{hero['id']}/level-up", body, status=status)

    return send


@pytest.fixture
def edit(call):
    def send(hero, **changes):
        return call("PATCH", f"/characters/{hero['id']}", changes)

    return send


def test_milestone_raises_everything_and_applies_once(call, create, options, level_up):
    bard = create(subclass="College of Lore")
    choices = options(bard)
    assert (choices["to_level"], choices["has_enough_xp"]) == (5, False)
    assert (choices["hit_points"], choices["features"]) == (6, ["Font of Inspiration"])
    assert (choices["needs_subclass"], choices["needs_feat"], choices["feats"]) == (False, False, {})
    spells = (choices["new_cantrips"], choices["new_spells"], choices["highest_spell_level"])
    assert spells == (0, 2, 3)

    raised = level_up(bard, 5, spells=[{"name": "Fear", "level": 3}])
    assert (raised["level"], raised["xp"], raised["hit_dice_remaining"]) == (5, 6500, 5)
    assert (raised["hp_max"], raised["hp_current"]) == (33, 33)
    assert raised["proficiency_bonus"] == 3
    assert "Font of Inspiration" in raised["unlocked_features"]
    assert raised["spells"] == [{"name": "Fear", "level": 3}]
    assert raised["spell_slots"]["3"] == {"current": 2, "max": 2}

    level_up(bard, 5, status=409)
    level_up(bard, 7, status=409)
    assert call("GET", "/state")["characters"] == [raised]


def test_enough_xp_for_several_levels(create, options, level_up, edit):
    bard = edit(create(), xp=14_000)
    assert options(bard)["has_enough_xp"] is True
    raised = level_up(bard, 5)
    assert (raised["xp"], raised["can_level_up"]) == (14_000, True)


def test_manual_changes_and_wounds_are_kept(create, level_up, edit):
    bard = create()
    features = [f for f in bard["unlocked_features"] if f != "Expertise"] + ["Lucky charm"]
    edit(bard, hp_max=40, hp_current=3, hit_dice_remaining=1, spell_slots_used={"1": 2})
    edit(bard, unlocked_features=features)
    raised = level_up(bard, 5)
    assert (raised["hp_max"], raised["hp_current"], raised["hit_dice_remaining"]) == (46, 9, 2)
    assert raised["spell_slots"]["1"]["current"] == 2
    assert raised["unlocked_features"] == [*features, "Font of Inspiration"]


def test_subclass_is_chosen_at_level_3(create, options, level_up):
    bard = create(level=2, subclass=None)
    assert options(bard)["needs_subclass"] is True
    level_up(bard, 3, status=422)
    raised = level_up(bard, 3, subclass="college of lore")
    assert raised["subclass"] == "College of Lore"
    assert "Cutting Words" in raised["unlocked_features"]
    level_up(bard, 4, status=422, subclass="Another", feat="Alert")


def test_missing_subclass_can_be_chosen_later(create, level_up):
    raised = level_up(create(level=5, subclass=None), 6, subclass="College of Lore")
    assert {"Cutting Words", "Magical Discoveries"} <= set(raised["unlocked_features"])


def test_used_pact_slots_follow_to_the_new_spell_level(create, level_up, edit):
    warlock = edit(create("Warlock", level=2), spell_slots_used={"1": 1})
    assert level_up(warlock, 3)["spell_slots"] == {"2": {"current": 1, "max": 2}}


# --- Feats -------------------------------------------------------------------


def test_improvement_raises_scores_and_hit_points(create, options, level_up):
    fighter = create("Fighter", level=3)
    assert fighter["hp_max"] == 25
    feats = options(fighter)["feats"]
    assert feats["Ability Score Improvement"]["increase"] == 2
    assert {"Alert", "Archery", "Grappler"} <= set(feats)
    assert "Boon of Fate" not in feats
    increases = {"CON": 1, "STR": 1}
    raised = level_up(fighter, 4, feat="ability score improvement", increases=increases)
    assert (raised["abilities"]["CON"], raised["abilities"]["STR"]) == (14, 9)
    assert raised["hp_max"] == 36
    choice = {"level": 4, "feat": "Ability Score Improvement", "increases": increases}
    assert raised["level_choices"] == [choice]
    assert "Ability Score Improvement" not in raised["unlocked_features"]


@pytest.mark.parametrize(
    "choices",
    [
        {},
        {"feat": "Ability Score Improvement"},
        {"feat": "Ability Score Improvement", "increases": {"CHA": 1}},
        {"feat": "Ability Score Improvement", "increases": {"CHA": 2, "STR": 1}},
        {"feat": "Ability Score Improvement", "increases": {"DEX": 2}},
        {"feat": "Alert", "increases": {"CHA": 1}},
        {"feat": "Grappler", "increases": {"CHA": 1}},
        {"feat": "Archery"},
        {"feat": "Boon of Fate", "increases": {"CHA": 1}},
        {"feat": "My feat", "increases": {"CHA": 1, "STR": 2}},
        {"feat": "Alert", "spells": [{"name": "Fear", "level": 3}, {"name": "FEAR", "level": 3}]},
        {"feat": "Alert", "class_name": "Wizard"},
    ],
)
def test_invalid_choices_change_nothing(call, create, level_up, choices):
    bard = create(level=3, abilities=ABILITIES | {"DEX": 19})
    level_up(bard, 4, status=422, **choices)
    assert call("GET", "/state")["characters"] == [bard]


def test_feats_and_increases_need_a_feat_level(create, level_up):
    bard = create()
    level_up(bard, 5, status=422, feat="Alert")
    level_up(bard, 5, status=422, increases={"CHA": 1})


def test_feats_are_listed_and_not_taken_twice(create, options, level_up):
    fighter = level_up(create("Fighter", level=3), 4, feat="Alert")
    assert "Alert" in fighter["unlocked_features"]
    fighter = level_up(fighter, 5)
    assert "Alert" not in options(fighter)["feats"]
    level_up(fighter, 6, status=422, feat="alert")
    raised = level_up(fighter, 6, feat="My feat", increases={"DEX": 1})
    assert raised["abilities"]["DEX"] == 15
    assert "My feat" in raised["unlocked_features"]


def test_epic_boons_and_the_highest_level(create, options, level_up):
    bard = create(level=18, abilities=ABILITIES | {"CHA": 20})
    raised = level_up(bard, 19, feat="Boon of Fate", increases={"CHA": 1})
    assert raised["abilities"]["CHA"] == 21
    raised = level_up(raised, 20)
    assert (raised["next_level_xp"], raised["can_level_up"]) == (None, False)
    options(raised, status=409)
    level_up(raised, 20, status=409)
    level_up(raised, 21, status=422)


def test_scores_near_the_maximum_leave_room_for_less():
    scores = dict.fromkeys(rules.ABILITIES, 20)
    full = rules.available_feats(scores, 4, [], [])["Ability Score Improvement"]
    assert (full.abilities, full.increase) == ((), 0)
    almost = rules.available_feats(scores | {"INT": 19}, 4, [], [])["Ability Score Improvement"]
    assert (almost.abilities, almost.increase) == (("INT",), 1)


# --- Spells ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("class_name", "level", "gained", "highest"),
    [
        ("Fighter", 5, (0, 0), 0),
        ("Paladin", 2, (0, 1), 1),
        ("Wizard", 4, (1, 2), 2),
        ("Warlock", 10, (1, 0), 5),
        ("Warlock", 11, (0, 2), 6),
        ("Warlock", 12, (0, 0), 6),
        ("Warlock", 17, (0, 2), 9),
        ("Warlock", 20, (0, 0), 9),
    ],
)
def test_spells_gained(class_name, level, gained, highest):
    assert rules.spells_gained(class_name, level) == gained
    assert rules.highest_spell_level(class_name, level) == highest
