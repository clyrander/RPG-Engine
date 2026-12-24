from __future__ import annotations

import pytest

from app.config import PROJECT_ROOT
from app.services import rules_engine as rules

LEVELS = range(1, 21)
SCORES = {"STR": 8, "DEX": 14, "CON": 13, "INT": 10, "WIS": 12, "CHA": 18}


def test_every_class_is_complete():
    assert len(rules.CLASSES) == 12
    assert len(rules.SKILLS) == 18
    assert set(rules.SKILLS.values()) < set(rules.ABILITIES)
    for name, entry in rules.CLASSES.items():
        assert len(entry["saving_throws"]) == 2, name
        assert {*entry["saving_throws"], *entry["primary_abilities"]} <= set(rules.ABILITIES)
        assert set(entry["skill_choices"]) <= set(rules.SKILLS), name
        assert len(entry["skill_choices"]) > entry["skill_count"], name
        assert {4, 8, 12, 16, 19} <= set(entry["feat_levels"]), name
        assert entry["subclass_levels"][0] == 3, name
        for features in entry["subclasses"].values():
            assert [int(level) for level in features] == entry["subclass_levels"], name


@pytest.mark.parametrize(
    ("class_name", "levels"),
    [("Fighter", [4, 6, 8, 12, 14, 16, 19]), ("Rogue", [4, 8, 10, 12, 16, 19])],
)
def test_classes_with_extra_feats(class_name, levels):
    assert rules.CLASSES[class_name]["feat_levels"] == levels


def test_features_follow_level_and_subclass():
    assert rules.class_features("Fighter", 1) == ["Fighting Style", "Second Wind", "Weapon Mastery"]
    assert "Improved Critical" in rules.class_features("Fighter", 3, "Champion")
    assert "Improved Critical" not in rules.class_features("Fighter", 2, "Champion")
    custom = rules.class_features("Fighter", 3, "My own subclass")
    assert custom == rules.class_features("Fighter", 3)


def test_more_uses_replace_the_earlier_feature():
    features = rules.class_features("Fighter", 17)
    assert [f for f in features if f.startswith("Action Surge")] == ["Action Surge (two uses)"]
    assert [f for f in features if f.startswith("Indomitable")] == ["Indomitable (three uses)"]
    # These are different spells, not more uses of one.
    warlock = rules.class_features("Warlock", 20)
    assert len([f for f in warlock if f.startswith("Mystic Arcanum")]) == 4


def test_feats_are_well_formed():
    for name, feat in rules.SRD["feats"].items():
        assert set(feat["abilities"]) <= set(rules.ABILITIES), name
        assert bool(feat["abilities"]) == bool(feat["increase"]), name
        assert (feat["max_score"] == 30) == (feat["category"] == "epic_boon"), name


@pytest.mark.parametrize(
    ("class_name", "level", "slots"),
    [
        ("Wizard", 1, {1: 2}),
        ("Cleric", 5, {1: 4, 2: 3, 3: 2}),
        ("Bard", 20, {1: 4, 2: 3, 3: 3, 4: 3, 5: 3, 6: 2, 7: 2, 8: 1, 9: 1}),
        ("Paladin", 1, {1: 2}),
        ("Ranger", 20, {1: 4, 2: 3, 3: 3, 4: 3, 5: 2}),
        ("Warlock", 1, {1: 1}),
        ("Warlock", 5, {3: 2}),
        ("Warlock", 17, {5: 4}),
        ("Fighter", 20, {}),
    ],
)
def test_spell_slots(class_name, level, slots):
    assert rules.spell_slots(class_name, level) == slots


def test_spell_attack_and_save_dc():
    assert rules.spell_attack_modifier("Bard", SCORES, 5) == 7
    assert rules.spell_save_dc("Bard", SCORES, 5) == 15
    assert rules.spell_attack_modifier("Monk", SCORES, 5) is None
    assert rules.spell_save_dc("Monk", SCORES, 5) is None


def test_every_caster_has_spells_for_its_slots():
    casters = {n: e["spellcasting"] for n, e in rules.CLASSES.items() if "spellcasting" in e}
    assert len(casters) == 8
    for name, casting in casters.items():
        assert len(casting["cantrips"]) == len(casting["prepared"]) == 20, name
        assert casting["prepared"] == sorted(casting["prepared"]), name
        assert bool(casting["spells"][0]) == bool(casting["cantrips"][0]), name
        for level in LEVELS:
            assert all(casting["spells"][slot] for slot in rules.spell_slots(name, level)), name
        listed = [spell for spells in casting["spells"] for spell in spells]
        assert len(listed) == len(set(listed)), name
    assert "Fireball" in casters["Wizard"]["spells"][3]
    # The SRD's class list leaves this out, but the spell's description includes it.
    assert "Mind Spike" in casters["Sorcerer"]["spells"][2]


def test_srd_attribution_is_in_the_readme():
    readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
    assert rules.SRD["attribution"] in " ".join(readme.replace("\n> ", "\n").split())
