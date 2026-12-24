from __future__ import annotations

import pytest

from app.db.campaign_db import campaign_db_path
from app.db.connection import open_db

ABILITIES = {"STR": 8, "DEX": 14, "CON": 13, "INT": 10, "WIS": 12, "CHA": 18}


@pytest.fixture
def db(game, settings):
    with open_db(campaign_db_path(settings, game.slug)) as conn:
        yield conn


@pytest.fixture
def play(game):
    """Play one turn per call, with these relationship updates."""
    count = 0

    def send(*updates, text="I wait"):
        nonlocal count
        count += 1
        game.answer("Fog.", relationship_updates=list(updates))
        turn = game.play(f"turn-{count:04}", text=text).json()
        assert (turn["status"], turn["parse_status"]) == ("complete", "ok")
        return turn

    return send


@pytest.fixture
def feelings(call):
    """Every relationship as (name, toward, bond, mood)."""

    def read():
        return [
            (item["name"], item["toward"], item["bond"], item["mood"])
            for item in call("GET", "/state")["relationships"]
        ]

    return read


@pytest.fixture
def create(call):
    def send(name, role="pc"):
        body = {"name": name, "role": role, "class_name": "Bard", "abilities": ABILITIES}
        return call("POST", "/characters", body, status=201)

    return send


def update(delta=0, kind="minor", name="Mira", **values):
    return {"name": name, "delta": delta, "kind": kind, **values}


# --- Limits ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("updates", "bond", "mood"),
    [
        ([update(1)], 0, 1),
        ([update(50)], 0, 2),
        ([update(-2)] * 5, 0, -2),
        ([update(4, "major")], 4, 0),
        ([update(-9, "major")], -4, 0),
        ([update(-3, "major")] * 3, -4, 0),
        # Both kinds together stay within the larger limit.
        ([update(4, "major"), update(2)], 4, 0),
        ([update(3, "major"), update(2)], 3, 1),
        ([update(-4, "major"), update(2)], -4, 2),
        ([update(4, "huge")], 0, 2),
        ([update(4, None)], 0, 2),
    ],
)
def test_changes_are_limited_per_turn(play, feelings, updates, bond, mood):
    play(*updates)
    assert feelings() == [("Mira", None, bond, mood)]


def test_scores_stop_at_the_ends_and_can_turn_at_once(play, call, feelings):
    for _ in range(4):
        play(update(4, "major"), update(2))
    assert feelings() == [("Mira", None, 10, 0)]
    play(update(2))
    assert feelings() == [("Mira", None, 10, 0)]
    play(update(-4, "major", event="Betrayed"))
    (item,) = call("GET", "/state")["relationships"]
    assert (item["score"], item["label"]) == (6, "Friendly")


def test_bad_updates_cost_nothing_else(game, call, feelings):
    bad = [5, {"delta": 1}, update("lots"), update(1, name=" "), update(10**30, name="Bo")]
    game.answer("Paid.", currency_delta={"gp": 5}, relationship_updates=[*bad, update(1)])
    assert game.play().json()["parse_status"] == "ok"
    assert call("GET", "/state")["coins"]["label"] == "5g"
    assert feelings() == [("Bo", None, 0, 2), ("Mira", None, 0, 1)]
    game.answer("Paid.", currency_delta={"gp": 5}, relationship_updates="Mira likes you")
    game.play("turn-0002")
    assert call("GET", "/state")["coins"]["total_cp"] == 1000


# --- Who feels what ----------------------------------------------------------


def test_feelings_of_the_players_own_character_are_ignored(play, create, feelings):
    create("Örjan")
    play(update(2, name="ÖRJAN", toward="Mira"), update(2, name="party", toward="Mira"))
    assert feelings() == []


def test_the_only_player_character_is_the_party(play, create, feelings):
    create("Örjan")
    play(update(1, toward="örjan"), update(1, toward="The Party"), update(1, toward="Bo"))
    assert feelings() == [("Mira", None, 0, 2), ("Mira", "Bo", 0, 1)]


def test_several_player_characters_are_told_apart(play, create, feelings):
    create("Örjan")
    create("Bo")
    play(update(1, toward="Örjan"), update(-1, toward="Bo"), update(2, toward="mira"))
    assert feelings() == [("Mira", "Örjan", 0, 1), ("Mira", "Bo", 0, -1)]


def test_a_renamed_character_keeps_relationships(play, call, create, feelings):
    hero = create("Bo", role="companion")
    play(update(1, name="Bo"), update(1, toward="Bo"))
    call("PATCH", f"/characters/{hero['id']}", {"name": "Björn"})
    assert feelings() == [("Björn", None, 0, 1), ("Mira", "Björn", 0, 1)]


# --- Fading ------------------------------------------------------------------


def test_moods_and_minor_events_fade_but_major_ones_stay(play, call, feelings):
    play(update(2, event="Laughed"), update(3, "major", event="Was rescued"))
    assert feelings() == [("Mira", None, 3, 1)]
    for _ in range(9):
        play()
    assert feelings() == [("Mira", None, 3, 1)]
    play()
    assert feelings() == [("Mira", None, 3, 0)]
    call("POST", "/turns/turn-0011/undo", {}, status=204)
    assert feelings() == [("Mira", None, 3, 1)]

    def memories():
        return [event["text"] for event in call("GET", "/state")["relationships"][0]["events"]]

    # Up to and including turn 20, as it happened in turn 1.
    for _ in range(10):
        play()
    assert memories() == ["Laughed", "Was rescued"]
    play()
    assert memories() == ["Was rescued"]


def test_only_the_newest_minor_events_are_kept(play, call):
    for number in range(5):
        play(update(event=f"Event {number}"), update(kind="major", event=f"Major {number}"))
    (item,) = call("GET", "/state")["relationships"]
    assert [e["text"] for e in item["events"] if e["kind"] == "minor"] == [
        "Event 2",
        "Event 3",
        "Event 4",
    ]
    assert len([e for e in item["events"] if e["kind"] == "major"]) == 5
