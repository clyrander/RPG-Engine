"""Background events: when they happen, and that they are the same every time."""

from __future__ import annotations

from string import Formatter

import pytest

from app.db.connection import transaction
from app.schemas.world import MAX_MINUTES
from app.services import state_service, world_service, world_ticks
from app.services.world_service import DAY
from tests.test_world_storage import conn  # noqa: F401
from tests.test_world_turns import tell, world  # noqa: F401


def pass_days(conn, days, turn_number=1):  # noqa: F811
    with transaction(conn):
        before = world_service.read_world(conn).minutes
        conn.execute("UPDATE world SET minutes = minutes + ?", (days * DAY,))
        return world_ticks.advance(conn, turn_number, before)


def test_a_new_day_brings_news(tell, world):  # noqa: F811
    tell(hours_passed=1)
    assert world()["rumors"] == []
    tell(hours_passed=24)
    tell(hours_passed=24)
    rumors = world()["rumors"]
    assert rumors
    assert rumors[0]["days_ago"] == 0


def test_the_world_moves_on_without_a_new_day(conn):  # noqa: F811
    assert pass_days(conn, 0, world_ticks.TICK_TURNS - 1) == 0
    assert pass_days(conn, 0, world_ticks.TICK_TURNS) == 1
    assert pass_days(conn, 0, world_ticks.TICK_TURNS + 1) == 0
    assert world_service.read_world(conn).ticks == 1


def test_regenerating_gives_the_same_events(call, tell, world):  # noqa: F811
    tell(hours_passed=48)
    before = world()
    call("POST", "/turns/turn-0001/regenerate", {"client_turn_id": "turn-9999"})
    assert world() == before
    call("POST", "/turns/turn-9999/undo", {}, status=204)
    assert world()["rumors"] == [] and world()["time"] == "Day 1, 08:00"


def test_rumors_reach_the_prompt_only_when_near(game, call, tell, world):  # noqa: F811
    tell(hours_passed=48)
    text = world()["rumors"][0]["text"]
    tell()
    assert text in game.prompt()
    call("POST", "/world/position", {"q": 500, "r": 500})
    tell()
    assert text not in game.prompt()


def test_a_long_time_stays_small_and_valid(conn):  # noqa: F811
    seen = set()
    for number in range(1, 200):
        pass_days(conn, 1, number)
        stored = world_service.read_realms(conn)
        assert all(0 <= item.tension <= 10 for item in stored.relations)
        rumors = world_service.read_rumors(conn)
        assert len(rumors) <= world_ticks.RUMORS_KEPT
        seen |= {item.kind for item in rumors}
        assert all("{" not in item.text for item in rumors)
    assert len(seen) >= 3
    world_service.check_all(conn)
    # A year at once works out only the last days.
    before = max(item.id for item in world_service.read_rumors(conn))
    assert pass_days(conn, 365) == 365
    assert max(item.id for item in world_service.read_rumors(conn)) <= before + 14
    state_service.read_state(conn)


def test_the_clock_can_reach_its_end(conn):  # noqa: F811
    with transaction(conn):
        conn.execute("UPDATE world SET minutes = ?", (MAX_MINUTES,))
        assert world_ticks.advance(conn, 1, MAX_MINUTES - DAY) == 1
    state_service.read_state(conn)


@pytest.mark.parametrize("group", world_ticks.TEXTS)
def test_event_texts_can_be_filled_in(group):
    allowed = {"place"} if group in ("trade", "trouble", "omen") else {"a", "b"}
    for text in world_ticks.TEXTS[group]:
        assert {name for _, name, _, _ in Formatter().parse(text) if name} == allowed
