"""Known people, items and places come back into the prompt when they are mentioned."""

from __future__ import annotations

import pytest

from app.services import world_brief
from app.services.prompt_service import _mention
from tests.test_world_turns import tell, world  # noqa: F401

LONG = "x" * 1900
RECALLED = "Other known places, mentioned lately:"


@pytest.mark.parametrize(
    ("name", "text", "expected"),
    [
        ("Örjan", "jag ser örjans båt", 2),
        ("Mira", "mira's lamp", 2),
        ("The Old Mill", "we go to old mill", 2),
        ("Baron Örjan", "örjan is here", 1),
        ("The Old Mill", "the old road", 0),
        ("Mira", "a miracle", 0),
    ],
)
def test_whole_names_match_better_than_parts(name, text, expected):
    assert _mention(name, text) == expected


def section(game, title):
    return game.prompt().split(f"{title}:\n")[1].split("\n\n")[0]


def test_an_early_person_is_kept_when_mentioned(game):
    people = [{"name": name, "note": LONG} for name in ("Örjan", "Ada", "Bo", "Cleo")]
    game.answer("Fog.", npc_updates=people)
    game.play("turn-0001")
    game.answer("Fog.")
    game.play("turn-0002")
    assert "Örjan" not in section(game, "Known characters")
    game.play("turn-0003", text="Jag letar efter Örjans hus")
    assert "- Örjan: Neutral" in section(game, "Known characters")


def test_an_early_item_is_kept_when_mentioned(game, call):
    for name in ("Silver Key", "Rope", "Tent", "Lamp"):
        call("POST", "/items", {"name": name, "note": LONG}, status=201)
    game.play("turn-0001")
    assert "Silver Key" not in section(game, "Inventory")
    game.play("turn-0002", text="I try the silver key")
    assert "- 1 x Silver Key" in section(game, "Inventory")


def test_a_distant_place_is_recalled_without_its_whereabouts(game, call, world):  # noqa: F811
    body = {"name": "Far Keep", "q": 90, "r": 0, "note": "Burned down"}
    call("POST", "/world/landmarks", body, status=201)
    game.play("turn-0001")
    assert RECALLED not in game.prompt()
    game.play("turn-0002", text="What do I know of Far Keep's lord?")
    # No distance or direction, which would tell where the party is.
    assert f"{RECALLED}\n- Far Keep, other. Burned down\n" in game.prompt()


def test_recalled_places_are_few_and_the_best_match_is_first(game, call, world):  # noqa: F811
    for number in range(world_brief.MAX_RECALLED + 2):
        body = {"name": f"Keep {number}", "q": 80 + number, "r": 0, "note": LONG}
        call("POST", "/world/landmarks", body, status=201)
    game.play(text="I ride to keep 5")
    text = section(game, "World")
    recalled = text.split(f"{RECALLED}\n")[1].split("\nPlaces nearby:")[0].splitlines()
    assert len(recalled) == world_brief.MAX_RECALLED
    assert recalled[0].startswith("- Keep 5, ")
    assert len(text) <= world_brief.MAX_WORLD


def test_a_crowded_place_is_recalled(game, call, world):  # noqa: F811
    for number in range(world_brief.MAX_PLACES + 1):
        body = {"name": f"Hut {number}", "q": 0, "r": 0}
        call("POST", "/world/landmarks", body, status=201)
    call("POST", "/world/landmarks", {"name": "Near Inn", "q": 0, "r": 2}, status=201)
    game.play(text="I look for the Near Inn")
    assert f"{RECALLED}\n- Near Inn, other\n" in game.prompt()
