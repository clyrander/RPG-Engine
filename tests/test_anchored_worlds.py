"""Campaigns with the places of their blueprint on the map: made, played, kept and shared."""

from __future__ import annotations

import json

import pytest

from app.db.campaign_db import campaign_db_path
from app.db.connection import open_db
from app.services import blueprint_service, world_layout, world_service
from app.services.world_atlas import AnchoredAtlas, Atlas
from tests.test_blueprints import CAMPAIGNS, SECRET, draft, full, make

PRESET = "the_dark_lighthouse"
HIDDEN = "The Undertow"


@pytest.fixture
def anchored(client):
    """Make a campaign from a preset and return its slug."""

    def build(preset=PRESET, **start):
        source = blueprint_service.get_preset(preset).model_dump(mode="json", by_alias=True)
        source["start"] |= start
        return make(client, source)["slug"]

    return build


@pytest.fixture
def db(settings):
    return lambda slug: open_db(campaign_db_path(settings, slug))


def view(client, slug):
    return client.get(f"{CAMPAIGNS}/{slug}/world").json()["map"]


def stored(conn):
    return conn.execute("SELECT value FROM campaign_meta WHERE key = 'world_layout'").fetchone()


@pytest.mark.parametrize("preset", [PRESET, "the_glass_caravan"])
def test_a_preset_has_its_places_on_the_map(client, anchored, db, preset):
    slug = anchored(preset, seed=42)
    source = blueprint_service.get_preset(preset)
    shown = view(client, slug)
    with db(slug) as conn:
        world, atlas = world_service.read_world(conn), world_service.read_atlas(conn)
    assert (world.seed, world.generator_version) == (42, 2)
    assert atlas == AnchoredAtlas(42, world_layout.plan(source, 42))
    assert shown["terrain"] == source.start.terrain
    landmarks = {item["name"]: item for item in shown["landmarks"]}
    for item in atlas.layout.places:
        assert (item.name in landmarks) == item.known
        if item.known:
            mark = landmarks[item.name]
            assert (mark["q"], mark["r"], mark["kind"]) == (item.q, item.r, item.kind)
            assert mark["source"] == "generated"
    # The start is the author's town, without a generated one beside it.
    here = [item for item in shown["landmarks"] if item["distance"] == 0]
    assert [(i["name"], i["note"]) for i in here] == [
        (source.start.location, "Where the story began.")
    ]


def test_a_start_in_a_region_still_has_a_home(client):
    region = {"name": "Fen", "type": "region", "map": {"terrain": "swamp"}}
    slug = make(client, draft(locations=[region], start={"location": "Fen"}))["slug"]
    shown = view(client, slug)
    assert shown["terrain"] == "swamp"
    # Something generated can be there too, as in any world.
    assert "village" in {i["kind"] for i in shown["landmarks"] if i["distance"] == 0}


def test_a_generated_home_never_takes_the_name_of_an_authored_place(client):
    start = Atlas(42).find_start(None)
    name = Atlas(42).home_at(start).name
    mill = {"name": name, "map": {"direction": "E", "distance": 3}}
    slug = make(client, draft(locations=[mill], start={"seed": 42}))["slug"]
    names = {item["name"]: item["distance"] for item in view(client, slug)["landmarks"]}
    assert names[name] == 3 and names[f"New {name}"] == 0


def test_the_seed_is_searched_for_only_without_one(anchored, db, monkeypatch):
    monkeypatch.setattr(world_layout, "SEARCH_SECONDS", 1000)
    monkeypatch.setattr(world_service, "MAX_SEEDS", 20)
    seeds = iter(range(20))
    monkeypatch.setattr(world_service, "_new_seed", lambda: next(seeds))
    source = blueprint_service.get_preset(PRESET)
    best, _ = world_layout.find(source, range(20))
    chosen = next(n for n in range(20) if n != best)
    for start, expected in (({"seed": chosen}, chosen), ({}, best)):
        with db(anchored(**start)) as conn:
            assert world_service.read_world(conn).seed == expected


def test_blueprints_without_places_get_a_plain_world(client, db):
    towns = [{"name": "Hamn", "type": "settlement"}]
    slug = make(client, draft(locations=towns, start={"location": "Hamn", "seed": 42}))["slug"]
    with db(slug) as conn:
        assert world_service.read_atlas(conn) == Atlas(42) and stored(conn) is None
    assert "Hamn" not in {item["name"] for item in view(client, slug)["landmarks"]}
    # Nor does one that wants no world.
    pinned = [towns[0] | {"map": {"kind": "harbor"}}]
    off = make(client, draft(locations=pinned, start={"location": "Hamn", "world": False}))
    with db(off["slug"]) as conn:
        assert world_service.read_world(conn).generator_version == 1 and stored(conn) is None


def test_another_world_forgets_the_layout(client, anchored, db):
    slug = anchored()
    answer = client.post(f"{CAMPAIGNS}/{slug}/world", json={"replace": True})
    assert answer.status_code == 201
    with db(slug) as conn:
        assert world_service.read_world(conn).generator_version == 1 and stored(conn) is None
    names = {item["name"] for item in view(client, slug)["landmarks"]}
    assert not names & {"Greyhaven", "The Lighthouse"}


def test_the_authors_places_can_be_renamed_but_not_deleted(client, anchored):
    slug = anchored()
    here = next(i for i in view(client, slug)["landmarks"] if i["name"] == "Greyhaven")
    url = f"{CAMPAIGNS}/{slug}/world/landmarks/{here['id']}"
    assert client.delete(url).status_code == 403
    assert client.patch(url, json={"name": "Dimhamn"}).json()["name"] == "Dimhamn"


# --- Playing -----------------------------------------------------------------


def test_travel_and_undo_follow_the_layout(game, db, anchored):
    slug = anchored(seed=42)
    game.url = f"{CAMPAIGNS}/{slug}/turns"
    before = view(game.client, slug)
    with db(slug) as conn:
        kept, atlas = stored(conn)[0], world_service.read_atlas(conn)
    tower = next(i for i in before["landmarks"] if i["name"] == "The Lighthouse")
    game.answer("You row out.", travel={"to": "The Lighthouse", "boat": True})
    assert game.play().status_code == 200
    start = before["position"]["q"], before["position"]["r"]
    where = f"The party is in {atlas.terrain_at(start)} at hex ({start[0]}, {start[1]})"
    assert where in game.prompt()
    after = view(game.client, slug)
    assert after["position"] == {"q": tower["q"], "r": tower["r"]}
    assert all(atlas.terrain_at((i["q"], i["r"])) == i["terrain"] for i in after["hexes"])
    assert game.client.post(f"{game.url}/turn-0001/undo", json={}).status_code == 204
    assert view(game.client, slug) == before
    with db(slug) as conn:
        assert stored(conn)[0] == kept


def test_hidden_places_reach_neither_the_player_nor_the_log(client, settings, db, caplog):
    caplog.set_level("INFO")
    slug = make(client, full())["slug"]
    with db(slug) as conn:
        assert SECRET in stored(conn)[0]
    for path in ("", "/state", "/world", "/world?radius=20", "/log"):
        response = client.get(f"{CAMPAIGNS}/{slug}{path}")
        assert response.status_code == 200 and SECRET not in response.text
    assert SECRET not in caplog.text


# --- Zip files ---------------------------------------------------------------


def copy_of(client, slug):
    exported = client.get(f"{CAMPAIGNS}/{slug}/export").content
    return client.post(f"{CAMPAIGNS}/import", content=exported)


def test_the_layout_follows_the_campaign(client, anchored, db):
    slug = anchored()
    copy = copy_of(client, slug).json()["slug"]
    assert view(client, copy) == view(client, slug)
    with db(slug) as one, db(copy) as other:
        assert world_service.read_atlas(one) == world_service.read_atlas(other)


def test_invalid_layouts_are_not_imported(client, anchored, db):
    slug = anchored()
    with db(slug) as conn:
        good = stored(conn)[0]
        far = json.loads(good)
        far["places"][0]["q"] = 10**9
        for value in ("{}", "not json", json.dumps(far)):
            conn.execute(
                "UPDATE campaign_meta SET value = ? WHERE key = 'world_layout'", (value,)
            )
            assert copy_of(client, slug).status_code == 422, value
        conn.execute("UPDATE campaign_meta SET value = ? WHERE key = 'world_layout'", (good,))
        # A layout belongs to version 2, and the other way around.
        conn.execute("UPDATE world SET generator_version = 1")
        assert copy_of(client, slug).status_code == 422
        conn.execute("UPDATE world SET generator_version = 2")
        assert copy_of(client, slug).status_code == 201
        conn.execute("DELETE FROM campaign_meta WHERE key = 'world_layout'")
        assert copy_of(client, slug).status_code == 422
