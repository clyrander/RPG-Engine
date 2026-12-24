from __future__ import annotations

import pytest

from app.services import rules_engine as rules

LEVELS = range(1, 21)
SCORES = {"STR": 8, "DEX": 14, "CON": 13, "INT": 10, "WIS": 12, "CHA": 18}


@pytest.mark.parametrize(
    ("score", "modifier"), [(1, -5), (8, -1), (9, -1), (10, 0), (11, 0), (15, 2), (20, 5), (30, 10)]
)
def test_ability_modifiers_round_down(score, modifier):
    assert rules.ability_modifier(score) == modifier


def test_proficiency_bonus_by_level():
    expected = [2] * 4 + [3] * 4 + [4] * 4 + [5] * 4 + [6] * 4
    assert [rules.proficiency_bonus(level) for level in LEVELS] == expected


@pytest.mark.parametrize(
    ("xp", "level"),
    [(0, 1), (299, 1), (300, 2), (6499, 4), (6500, 5), (354_999, 19), (355_000, 20), (10**9, 20)],
)
def test_level_for_xp(xp, level):
    assert rules.level_for_xp(xp) == level


def test_xp_thresholds_match_their_levels():
    assert [rules.level_for_xp(rules.xp_for_level(level)) for level in LEVELS] == list(LEVELS)


@pytest.mark.parametrize("level", [0, 21, -1])
def test_levels_outside_the_rules_are_refused(level):
    for call in (
        lambda: rules.proficiency_bonus(level),
        lambda: rules.xp_for_level(level),
        lambda: rules.max_hit_points("Bard", level, 10),
        lambda: rules.class_features("Bard", level),
        lambda: rules.spell_slots("Bard", level),
    ):
        with pytest.raises(ValueError):
            call()


def test_skills_and_saves():
    def stealth(**options):
        return rules.skill_modifier("Stealth", SCORES, 5, **options)

    assert stealth() == 2
    assert stealth(proficient=True) == 5
    assert stealth(proficient=True, expertise=True) == 8
    assert stealth(expertise=True) == 2
    assert rules.save_modifier("STR", SCORES, 5) == -1
    assert rules.save_modifier("STR", SCORES, 5, proficient=True) == 2


@pytest.mark.parametrize(
    ("class_name", "level", "constitution", "expected"),
    [
        ("Barbarian", 1, 16, 15),
        ("Barbarian", 20, 24, 19 + 19 * 14),
        ("Fighter", 5, 14, 12 + 4 * 8),
        ("Rogue", 3, 10, 8 + 2 * 5),
        ("Wizard", 1, 8, 5),
        # Every level gives at least one hit point.
        ("Wizard", 20, 1, 1 + 19),
    ],
)
def test_max_hit_points(class_name, level, constitution, expected):
    assert rules.max_hit_points(class_name, level, constitution) == expected


# --- Dice --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("rolls", "mode", "natural"),
    [([12], "normal", 12), ([5, 17], "advantage", 17), ([5, 17], "disadvantage", 5)],
)
def test_checks_use_the_right_roll(rolls, mode, natural):
    result = rules.resolve_check(rolls, 3, 15, mode=mode)
    assert (result.natural, result.total) == (natural, natural + 3)
    assert result.success == (natural + 3 >= 15)


def test_only_attacks_always_hit_on_20_and_miss_on_1():
    assert not rules.resolve_check([20], 0, 25).success
    assert rules.resolve_check([1], 10, 5).success
    hit = rules.resolve_check([20], 0, 25, is_attack=True)
    assert (hit.success, hit.critical) == (True, True)
    assert not rules.resolve_check([1], 10, 5, is_attack=True).success


@pytest.mark.parametrize(("rolls", "mode"), [([], "normal"), ([1, 2], "normal"), ([1], "advantage")])
def test_wrong_number_of_rolls_is_refused(rolls, mode):
    with pytest.raises(ValueError):
        rules.resolve_check(rolls, 0, 10, mode=mode)


def test_dice_notation(monkeypatch):
    monkeypatch.setattr(rules.secrets, "randbelow", lambda sides: sides - 1)
    for notation, rolls, total in (
        ("2d6+3", (6, 6), 15),
        ("d20", (20,), 20),
        (" 1D8 - 1 ", (8,), 7),
        ("100d4", (4,) * 100, 400),
    ):
        result = rules.roll_dice(notation)
        assert (result.rolls, result.total) == (rolls, total)


def test_dice_stay_within_their_sides():
    assert {roll for _ in range(20) for roll in rules.roll_dice("100d4").rolls} == {1, 2, 3, 4}


@pytest.mark.parametrize(
    "notation", ["", "5", "0d6", "101d6", "9999d6", "1d7", "1d0", "2d6+", "2d6+1d4", "٢d6", "d20x"]
)
def test_bad_dice_are_refused(notation):
    with pytest.raises(ValueError):
        rules.roll_dice(notation)
