"""Fights: turn order, enemies' hit points, and who is bloodied or defeated."""

from __future__ import annotations

import pytest

from app.services import rules_engine as rules

ABILITIES = {"STR": 10, "DEX": 10, "CON": 10, "INT": 10, "WIS": 10, "CHA": 10}
GOBLINS = {"name": "Goblin", "count": 2, "hp": 7, "ac": 15, "initiative": -2}
OVER = "No enemies are left standing, so the fight is over"


@pytest.fixture(autouse=True)
def rolls(monkeypatch):
    """Every initiative roll is a 10, so that the bonus decides the order."""
    real = rules.roll_dice

    def roll(notation):
        return rules.DiceRoll((10,), 0) if notation == "1d20" else real(notation)

    monkeypatch.setattr(rules, "roll_dice", roll)


@pytest.fixture
def create(call):
    def send(name="Mira", role="pc"):
        body = {"name": name, "class_name": "Fighter", "abilities": ABILITIES, "role": role}
        return call("POST", "/characters", body, status=201)

    return send


@pytest.fixture
def turn(game):
    """Play a turn with these changes, and return the lines after the story."""
    numbers = iter(range(1, 100))

    def play(**changes):
        game.answer("Hm.", **changes)
        response = game.play(f"turn-{next(numbers):04}")
        assert response.status_code == 200, response.text
        return [message["text"] for message in response.json()["messages"]][1:]

    return play


@pytest.fixture
def order(call):
    """The round, and everyone's name and status, with a star at whose turn it is."""

    def read():
        combat = call("GET", "/state")["combat"]
        if combat is None:
            return None
        return combat["round"], [
            f"{'*' if item['is_active'] else ''}{item['name']} {item['status']}"
            for item in combat["combatants"]
        ]

    return read


def hit(name, amount, kind="damage"):
    return {"character": name, "type": kind, "amount": amount}


@pytest.mark.parametrize(
    ("hp", "hp_max", "expected"),
    [
        (0, 10, False),
        (1, 10, True),
        (5, 10, True),
        (6, 10, False),
        (3, 7, True),
        (4, 7, False),
        (1, 1, False),
    ],
)
def test_bloodied_is_half_or_less_but_not_zero(hp, hp_max, expected):
    assert rules.is_bloodied(hp, hp_max) is expected


def test_a_fight_starts_with_rolled_initiative(create, turn, order):
    create()
    assert order() is None
    # The flag is not needed when there are enemies.
    notes = turn(enemies=[GOBLINS, {"name": "Wolf", "hp": 11, "initiative": 4}])
    assert notes == ["Initiative: Wolf (14), Mira (10), Goblin 1 (8), Goblin 2 (8)"]
    assert order() == (1, ["*Wolf up", "Mira up", "Goblin 1 up", "Goblin 2 up"])


def test_the_app_decides_who_is_bloodied_and_defeated(create, turn, order):
    create()
    turn(in_combat=True, enemies=[GOBLINS])
    notes = turn(hp_changes=[hit("Goblin 1", 4), hit("goblin 2", 6)])
    assert notes == ["Goblin 1 takes 4 damage, Bloodied", "Goblin 2 takes 6 damage, Bloodied"]
    notes = turn(hp_changes=[hit("Goblin 1", 5, "healing"), hit("Goblin 2", 99)])
    assert notes == ["Goblin 1 is healed, no longer Bloodied", "Goblin 2 takes 99 damage, defeated"]
    assert order()[1] == ["*Mira up", "Goblin 1 up", "Goblin 2 defeated"]
    notes = turn(hp_changes=[hit("Goblin 2", 5, "healing")])
    assert notes == ["Goblin 2 is defeated and cannot be healed"]


def test_hit_points_are_for_the_dungeon_master_only(game, call, create, turn):
    create()
    turn(enemies=[GOBLINS])
    turn(hp_changes=[hit("Goblin 1", 4)])
    turn()
    assert "- 8 Goblin 1 (enemy), hp 3/7, ac 15, Bloodied\n" in game.prompt()
    enemy = call("GET", "/state")["combat"]["combatants"][1]
    shown = {"id", "character_id", "name", "is_enemy", "initiative", "is_active", "status"}
    assert set(enemy) == shown
