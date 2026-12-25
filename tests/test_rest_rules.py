from __future__ import annotations

from app.schemas.character import Character
from app.services import rest_service
from app.services import rules_engine as rules

ABILITIES = {"STR": 8, "DEX": 14, "CON": 14, "INT": 16, "WIS": 12, "CHA": 18}


def hero(class_name="Fighter", level=5, **changes) -> Character:
    values = {
        "id": 1,
        "name": "Mira",
        "role": "pc",
        "class_name": class_name,
        "level": level,
        "hp_current": 10,
        "hp_max": 40,
        "hit_dice_remaining": level,
        "abilities": ABILITIES,
        "unlocked_features": rules.class_features(class_name, level),
    }
    return Character.model_validate(values | changes)


def test_short_rest_spends_only_the_hit_dice_that_help():
    # 12, 3 and 11 hit points with Constitution, stopping at the maximum.
    rested, note = rest_service.short_rest(hero(hp_current=15), [10, 1, 9, 9])
    assert (rested.hp_current, rested.hit_dice_remaining) == (40, 2)
    assert note == "Mira takes a Short Rest: 40/40 HP, 3d10 Hit Dice spent (10, 1, 9)"


def test_a_hit_die_always_heals_and_cannot_be_spent_twice():
    frail = hero(abilities=ABILITIES | {"CON": 1}, hit_dice_remaining=1)
    rested, _ = rest_service.short_rest(frail, [1, 10])
    assert (rested.hp_current, rested.hit_dice_remaining) == (11, 0)


def test_short_rest_gives_back_uses_by_feature():
    used = {"Second Wind": 2, "Action Surge": 1}
    rested, _ = rest_service.short_rest(hero(features_used=used), [])
    assert rested.features_used == {"Second Wind": 1}


def test_only_pact_slots_return_on_a_short_rest():
    warlock, _ = rest_service.short_rest(hero("Warlock", spell_slots_used={3: 2}), [])
    wizard, _ = rest_service.short_rest(hero("Wizard", spell_slots_used={3: 2}), [])
    assert (warlock.spell_slots_used, wizard.spell_slots_used) == ({}, {3: 2})


def test_arcane_recovery_works_once_per_long_rest():
    wizard = hero("Wizard", spell_slots_used={1: 3, 2: 1, 3: 1})
    # Three levels' worth at level 5.
    once, _ = rest_service.short_rest(wizard, [], recover=True)
    assert once.spell_slots_used == {1: 3, 2: 1}
    assert once.features_used == {"Arcane Recovery": 1}
    twice, _ = rest_service.short_rest(once, [], recover=True)
    assert twice.spell_slots_used == once.spell_slots_used
    unused, _ = rest_service.short_rest(hero("Wizard"), [], recover=True)
    assert unused.features_used == {}


def test_sorcerous_restoration_returns_half_the_level_in_points():
    sorcerer = hero("Sorcerer", 6, features_used={"Font of Magic": 5})
    rested, _ = rest_service.short_rest(sorcerer, [], recover=True)
    assert rested.features_used == {"Font of Magic": 2, "Sorcerous Restoration": 1}


def test_long_rest_restores_everything():
    tired = hero(
        "Wizard",
        temp_hp=4,
        hit_dice_remaining=0,
        spell_slots_used={1: 4},
        features_used={"Arcane Recovery": 1},
    )
    rested, _ = rest_service.long_rest(tired)
    assert (rested.hp_current, rested.temp_hp, rested.hit_dice_remaining) == (40, 0, 5)
    assert (rested.spell_slots_used, rested.features_used) == ({}, {})


def test_those_at_zero_hit_points_gain_little():
    stable = hero(hp_current=0, death_save_successes=3)
    assert rest_service.short_rest(stable, [5])[0] == stable
    woken, _ = rest_service.long_rest(stable)
    assert (woken.hp_current, woken.death_save_successes, woken.hit_dice_remaining) == (1, 0, 5)
    dead = hero(hp_current=0, death_save_failures=3)
    assert rest_service.long_rest(dead)[0] == dead
