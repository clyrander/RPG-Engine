from __future__ import annotations

import json

import pytest

from app.db.connection import transaction
from app.errors import Conflict
from app.services import state_service, world_service
from tests.test_world_storage import conn, play, travel, visited  # noqa: F401


def test_undo_forgets_the_way(conn):  # noqa: F811
    before, places = state_service.read_state(conn), visited(conn)
    turn_id = play(conn, travel)
    assert state_service.read_state(conn) != before
    with transaction(conn):
        state_service.roll_back(conn, turn_id)
        conn.execute("DELETE FROM turns WHERE id = ?", (turn_id,))
    assert (state_service.read_state(conn), visited(conn)) == (before, places)


def test_undo_only_touches_parts_the_turn_changed(conn):  # noqa: F811
    turn_id = play(conn, lambda db, _: db.execute("UPDATE world SET minutes = minutes + 10"))
    with transaction(conn):
        world_service.write_position(conn, (3, 3))
    assert state_service.plan_rollback(conn, turn_id).edited == ()
    with transaction(conn):
        state_service.roll_back(conn, turn_id)
    world = world_service.read_world(conn)
    assert (world.q, world.r, world.minutes) == (3, 3, world_service.START_MINUTES)


def test_moving_the_party_back_needs_consent(conn):  # noqa: F811
    turn_id = play(conn, travel)
    with transaction(conn):
        world_service.write_position(conn, (3, 3))
    assert state_service.plan_rollback(conn, turn_id).edited == ("position",)


@pytest.mark.parametrize("change", ["replaced", "off", "older"])
def test_undo_leaves_another_world_alone(conn, change):  # noqa: F811
    turn_id = play(conn, travel)
    with transaction(conn):
        if change == "replaced":
            world_service.set_up(conn, replace=True)
        elif change == "off":
            world_service.set_enabled(conn, False)
        else:
            # As saved by the app before migration v8.
            for column in ("state_before", "state_after"):
                state = json.loads(conn.execute(f"SELECT {column} FROM turns").fetchone()[0])
                for part in ("world_seed", *state_service.WORLD_PARTS):
                    del state[part]
                conn.execute(f"UPDATE turns SET {column} = ?", (json.dumps(state),))
    world = world_service.read_world(conn)
    assert state_service.plan_rollback(conn, turn_id).edited == ()
    with transaction(conn):
        state_service.roll_back(conn, turn_id)
    assert world_service.read_world(conn) == world


def test_a_damaged_world_in_a_snapshot_changes_nothing(conn):  # noqa: F811
    turn_id = play(conn, travel)
    state = json.loads(conn.execute("SELECT state_before FROM turns").fetchone()[0])
    state["realms"]["relations"] = [{"realm_a": 98, "realm_b": 99, "tension": 5}]
    conn.execute("UPDATE turns SET state_before = ?", (json.dumps(state),))
    before = state_service.read_state(conn)
    with pytest.raises(Conflict, match="damaged"), transaction(conn):
        state_service.roll_back(conn, turn_id, discard_edits=True)
    assert state_service.read_state(conn) == before
