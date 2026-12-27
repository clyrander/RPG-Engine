"""Setting up, storing and undoing the world, without playing through the LLM."""

from __future__ import annotations

import pytest

from app.db.campaign_db import migrate_campaign
from app.db.connection import open_db, transaction, utc_now
from app.db.migrations import CAMPAIGN_MIGRATIONS, migrate
from app.errors import Conflict
from app.services import state_service, world_service
from app.services import world_generator as generator
from app.services.hexgrid import neighbours


@pytest.fixture
def conn(tmp_path):
    """A campaign with a world."""
    path = tmp_path / "campaign.db"
    migrate_campaign(path, create=True)
    with open_db(path) as connection:
        with transaction(connection):
            world_service.set_up(connection)
        yield connection


def play(conn, change) -> int:
    """Save a completed turn that changes something."""
    with transaction(conn):
        turn_id = conn.execute(
            """
            INSERT INTO turns (client_turn_id, status, player_text, created_at)
            VALUES ('turn-0001', 'complete', 'hi', ?)
            """,
            (utc_now(),),
        ).lastrowid
        state_service.save_snapshot(conn, turn_id)
        change(conn, turn_id)
        state_service.save_outcome(conn, turn_id)
    return turn_id


def travel(conn, turn_id):
    """Walk ten hexes, whatever is there."""
    world = world_service.read_world(conn)
    path = [(world.q + number, world.r) for number in range(1, 11)]
    world_service.visit(conn, world_service.read_atlas(conn), path, turn_id)
    world_service.write_position(conn, path[-1])


def visited(conn):
    return {tuple(row) for row in conn.execute("SELECT q, r FROM world_hexes")}


def test_old_campaigns_get_a_seed_but_no_world(tmp_path):
    seeds = set()
    for name in ("a.db", "b.db"):
        path = tmp_path / name
        migrate(path, CAMPAIGN_MIGRATIONS[:7], create=True)
        migrate_campaign(path)
        with open_db(path) as conn:
            world = world_service.read_world(conn)
            assert not world.enabled and world_service.read_parts(conn) == {}
            seeds.add(world.seed)
    assert len(seeds) == 2


def test_a_new_world_has_a_home_and_neighbours(conn):
    world = world_service.read_world(conn)
    here = (world.q, world.r)
    kinds = {item.kind for item in world_service.read_landmarks(conn) if (item.q, item.r) == here}
    assert kinds & generator.SETTLEMENTS
    first = world_service.read_realms(conn).realms[0]
    assert (first.cell_x, first.cell_y) == generator.realm_at(world.seed, here)
    assert visited(conn) == {here}
    world_service.check_all(conn)


def test_starting_goals_and_adjectives_are_not_repeated(conn, monkeypatch):
    adjectives = generator.TABLES["adjectives"]
    replaced = 0
    for seed in range(60):
        monkeypatch.setattr(world_service, "_new_seed", lambda seed=seed: seed)
        with transaction(conn):
            world_service.set_up(conn, replace=True)
        realms = world_service.read_realms(conn).realms
        assert len({realm.note for realm in realms}) == len(realms)
        generated = [i for i in world_service.read_landmarks(conn) if i.source == "generated"]
        used = [
            word
            for item in generated
            if item.kind not in generator.SETTLEMENTS
            for word in item.name.split()
            if word in adjectives
        ]
        assert len(set(used)) == min(len(used), len(adjectives))
        replaced += any(
            generator.place_at(seed, (item.q, item.r)).name != item.name for item in generated
        )
    # Without the rule, some of these worlds would repeat themselves.
    assert replaced


@pytest.mark.parametrize("terrain", ["coast", "desert", "tundra"])
def test_the_start_has_the_wanted_terrain(conn, terrain):
    old = world_service.read_world(conn)
    with pytest.raises(Conflict), transaction(conn):
        world_service.set_up(conn, terrain=terrain)
    assert world_service.read_world(conn) == old
    with transaction(conn):
        world_service.set_up(conn, terrain=terrain, replace=True)
    world = world_service.read_world(conn)
    assert generator.terrain_at(world.seed, (world.q, world.r)) == terrain
    assert world.seed != old.seed


def test_visits_find_what_is_there_and_nothing_twice(conn):
    turn_id = play(conn, travel)
    seed = world_service.read_world(conn).seed
    known = {(item.q, item.r) for item in world_service.read_landmarks(conn)}
    cells = {(item.cell_x, item.cell_y) for item in world_service.read_realms(conn).realms}
    for place in visited(conn):
        for near in (place, *neighbours(place)):
            assert generator.place_at(seed, near) is None or near in known
            assert generator.realm_at(seed, near) in cells | {None}
    assert len(visited(conn)) == 11
    before = state_service.read_state(conn)
    with transaction(conn):
        world_service.visit(conn, world_service.read_atlas(conn), visited(conn), turn_id)
    assert state_service.read_state(conn) == before
