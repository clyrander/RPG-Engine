"""What the author wrote about the world, as it comes up in play: hidden places, regions, rumors
and encounters."""

from __future__ import annotations

import json

import pytest

from app.db.campaign_db import campaign_db_path, migrate_campaign
from app.db.connection import open_db, transaction
from app.db.migrations import CAMPAIGN_MIGRATIONS, migrate
from app.schemas.blueprint import Encounter
from app.schemas.world import Journeys
from app.schemas.world_layout import Layout
from app.services import bible_service, state_service, world_authored, world_service, world_ticks
from app.services.hexgrid import in_range, walk
from app.services.world_atlas import AUTHORED_CELL, AnchoredAtlas
from tests.test_blueprints import CAMPAIGNS, HERO, SECRET, check, draft, make, paths
from tests.test_world_turns import tell  # noqa: F401

CAVE, CELLAR = f"{SECRET} Cave", f"{SECRET} Cellar"
AMBUSH = f"{SECRET} ambush"


def place(name, direction=None, distance=None, *, known=True, **parts):
    pin = {"direction": direction, "distance": distance}
    return {"name": name, "parent": "Vale", "known": known, "map": pin, **parts}


def blueprint(**parts):
    vale = {
        "name": "Vale",
        "type": "region",
        # Dry land everywhere, so that the party can walk anywhere in it.
        "map": {"terrain": "grassland", "radius": 8},
        "encounters": [{"text": AMBUSH}],
    }
    rumor = {"text": "The mill grinds at night", "truth": f"{SECRET} bones"}
    values = {
        "locations": [
            vale,
            {"name": "Town", "type": "settlement", "parent": "Vale", "map": {"kind": "town"}},
            place("Mill", "W", 4, rumors=[rumor]),
            place(CELLAR, "E", 1, known=False),
            place(CAVE, "E", 4, known=False, rumors=[{"text": f"{SECRET} howls"}]),
        ],
        "story": {"main": {"truth": "t", "hook": "h"}},
        "start": {"location": "Town", "seed": 42},
    }
    return draft(**{**values, **parts})


@pytest.fixture
def vale(game):
    """Play in a campaign from the blueprint, instead of the plain one."""
    game.slug = make(game.client, blueprint(), characters=[HERO])["slug"]
    game.url = f"{CAMPAIGNS}/{game.slug}/turns"
    return game


@pytest.fixture
def db(vale, settings):
    with open_db(campaign_db_path(settings, vale.slug)) as conn:
        yield conn


@pytest.fixture
def view(vale, call):
    return lambda: call("GET", "/world")["map"]


@pytest.fixture
def always(monkeypatch):
    monkeypatch.setattr(world_authored, "ENCOUNTER_CHANCE", 100)


def names(view):
    return {item["name"]: item for item in view["landmarks"]}


def spot_of(db, name):
    layout = world_service.read_atlas(db).layout
    return next((i.q, i.r) for i in layout.places if i.name == name)


def talk(game, text="I wait", turn_id="turn-ooc1", **changes):
    game.answer("Very well.", **changes)
    body = {"client_turn_id": turn_id, "text": text, "ooc": True}
    response = game.client.post(game.url, json=body)
    assert response.status_code == 200, response.text


def go(direction, distance):
    return {"direction": direction, "distance": distance}


# --- Hidden places -----------------------------------------------------------


def test_passing_beside_a_hidden_place_reveals_it(vale, tell, view, db):  # noqa: F811
    assert CAVE not in names(view())
    notes = tell(travel=go("E", 3))
    # The cellar was entered on the way, and the cave is in the next hex.
    assert notes[1:] == [f"Discovered {CELLAR}", f"Discovered {CAVE}"]
    found = names(view())[CAVE]
    assert (found["q"], found["r"]) == spot_of(db, CAVE)
    assert found["source"] == "generated" and "origin" not in found
    assert tell(travel=go("E", 1))[1:] == []


def test_leaving_does_not_give_away_what_was_beside_the_party(vale, tell, view):  # noqa: F811
    assert len(tell(travel=go("W", 2))) == 1
    assert CELLAR not in names(view())
    # Coming back past it does.
    assert f"Discovered {CELLAR}" in tell(travel={"to": "Town"})


@pytest.mark.parametrize("change", ["landmark", "travel"])
def test_a_place_that_is_named_appears_where_the_author_has_it(
    vale,
    tell,  # noqa: F811
    view,
    db,
    change,
):
    wrong = {"name": f"the {CAVE.upper()}", "direction": "S", "distance": 9, "note": "Dark"}
    changes = {"new_landmarks": [wrong]} if change == "landmark" else {"travel": {"to": CAVE}}
    assert f"Discovered {CAVE}" in tell(**changes)
    found = names(view())[CAVE]
    assert (found["q"], found["r"]) == spot_of(db, CAVE)
    assert (found["distance"] == 0) == (change == "travel")


def test_the_story_alone_reveals_nothing(vale, view):
    vale.answer(f"Someone whispers of {CAVE}.")
    vale.play()
    assert CAVE not in names(view())


def test_out_of_character_nothing_is_revealed(vale, view, db, always):
    guess = {"name": CAVE, "direction": "N"}
    talk(vale, f"Take us to {CAVE}", new_landmarks=[guess], travel={"to": CAVE})
    assert CAVE not in names(view())
    talk(vale, turn_id="turn-ooc2", travel=go("E", 4))
    assert not {CAVE, CELLAR} & set(names(view()))
    assert world_service.read_journeys(db) == Journeys()


def test_a_renamed_place_is_not_found_again(vale, call, tell, view):  # noqa: F811
    tell(travel=go("E", 4))
    found = names(view())[CAVE]
    call("PATCH", f"/world/landmarks/{found['id']}", {"name": "Our Cave"})
    call("DELETE", f"/world/landmarks/{found['id']}", status=403)
    tell(travel={"to": "Town"})
    tell(travel={"to": CAVE}, new_landmarks=[CAVE])
    assert CAVE not in names(view()) and names(view())["Our Cave"]["distance"] == 0
    # Known under its new name too, so what is said there is no longer secret.
    vale.play("turn-look", f"I search {CAVE}")
    assert f"Rumor at {CAVE}: {SECRET} howls" in vale.prompt().partition("SECRETS OF THIS SCENE")[0]


def test_a_guessed_name_moves_to_the_right_place(vale, call, tell, view, db):  # noqa: F811
    body = {"name": CAVE, "q": 50, "r": 50, "note": "Mine"}
    call("POST", "/world/landmarks", body, status=201)
    tell(new_landmarks=[CAVE])
    found = names(view())[CAVE]
    assert (found["q"], found["r"]) == spot_of(db, CAVE)
    assert (found["source"], found["note"]) == ("generated", "Mine")


def test_the_player_moving_the_party_finds_places_too(vale, call, view, db):
    q, r = spot_of(db, CAVE)
    call("POST", "/world/position", {"q": q, "r": r})
    assert CAVE in names(view())


def test_undo_hides_a_place_again(vale, tell, view, db):  # noqa: F811
    before = state_service.read_state(db)
    tell(travel=go("E", 4))
    assert vale.client.post(f"{vale.url}/turn-0001/undo", json={}).status_code == 204
    assert state_service.read_state(db) == before


# --- Regions -----------------------------------------------------------------


def test_known_regions_are_realms_and_the_rest_is_generated(vale, view, db):
    shown = view()
    vale_realm = next(item for item in shown["realms"] if item["name"] == "Vale")
    assert shown["realm_id"] == vale_realm["id"]
    assert (vale_realm["kind"], vale_realm["note"], vale_realm["relations"]) == ("region", "", [])
    atlas = world_service.read_atlas(db)
    start = atlas.find_start(None)
    assert {atlas.realm_at(spot) for spot in in_range(start, 8)} == {(AUTHORED_CELL, 0)}
    outside = atlas.realm_at(walk(start, "W", 9)[-1])
    assert outside is None or outside[0] != AUTHORED_CELL
    world_service.check_all(db)


def test_hidden_regions_only_shape_the_land(client):
    locations = blueprint()["locations"]
    locations[0] |= {"known": False, "name": f"{SECRET} Vale"}
    slug = make(client, blueprint(locations=locations))["slug"]
    shown = client.get(f"{CAMPAIGNS}/{slug}/world").json()["map"]
    assert shown["terrain"] == "grassland" and SECRET not in json.dumps(shown["realms"])


def test_the_smallest_region_rules_and_old_layouts_keep_their_realms():
    regions = [
        {"name": name, "q": 0, "r": 0, "radius": radius, "terrain": "hills", "realm": True}
        for name, radius in (("Large", 6), ("Small", 2))
    ]
    values = {"start": {"q": 0, "r": 0}, "places": [], "regions": regions, "terrain": []}
    atlas = AnchoredAtlas(42, Layout.model_validate(values))
    assert atlas.realm_info(atlas.realm_at((1, 0))).name == "Small"
    assert atlas.realm_info(atlas.realm_at((5, 0))).name == "Large"
    for region in regions:
        del region["realm"]
    old = AnchoredAtlas(42, Layout.model_validate(values))
    assert old.realm_at((1, 0))[0] != AUTHORED_CELL


# --- Rumors ------------------------------------------------------------------


def test_a_rumor_is_heard_on_the_first_visit(vale, tell, view):  # noqa: F811
    assert view()["rumors"] == []
    tell(travel={"to": "Mill"})
    (rumor,) = view()["rumors"]
    assert (rumor["text"], rumor["kind"], rumor["distance"]) == (
        "The mill grinds at night",
        "local",
        0,
    )
    tell(travel={"to": "Town"})
    tell(travel={"to": "Mill"})
    assert [i["text"] for i in view()["rumors"]].count(rumor["text"]) == 1


def test_the_story_begins_with_what_people_say_there(client):
    locations = blueprint()["locations"]
    locations[1]["rumors"] = [{"text": "The well is dry"}]
    slug = make(client, blueprint(locations=locations))["slug"]
    shown = client.get(f"{CAMPAIGNS}/{slug}/world").json()["map"]
    assert [item["text"] for item in shown["rumors"]] == ["The well is dry"]


def test_the_authors_rumors_also_come_with_the_days(vale, db):
    heard = set()
    for _ in range(60):
        with transaction(db):
            before = world_service.read_world(db).minutes
            db.execute("UPDATE world SET minutes = minutes + ?", (world_service.DAY,))
            world_ticks.advance(db, 0, before)
        heard |= {item.text for item in world_service.read_rumors(db)}
    assert "The mill grinds at night" in heard and SECRET not in "".join(heard)


@pytest.mark.parametrize("world", [True, False])
def test_rumors_are_in_the_scene_with_their_truth_apart(game, world):
    start = {"location": "Town", "world": world}
    game.slug = make(game.client, blueprint(start=start))["slug"]
    game.url = f"{CAMPAIGNS}/{game.slug}/turns"
    game.play(text=f"I ask about the Mill and {CAVE}")
    public, _, secret = game.prompt().partition("SECRETS OF THIS SCENE")
    assert "Rumor at Mill: The mill grinds at night" in public and SECRET not in public
    assert f"{SECRET} bones" in secret and f"{SECRET} howls" not in secret
    talk(game, "What about the Mill?")
    assert "grinds at night" in game.prompt() and f"{SECRET} bones" not in game.prompt()


# --- Encounters --------------------------------------------------------------


def test_an_encounter_is_told_once_in_the_next_turn(vale, tell, db, always):  # noqa: F811
    tell(travel=go("W", 1))
    assert AMBUSH not in vale.prompt()
    assert world_service.read_journeys(db) == Journeys(count=1, waiting=AMBUSH)
    tell()
    assert "THIS HAPPENS NOW" in vale.prompt() and AMBUSH in vale.prompt()
    assert world_service.read_journeys(db) == Journeys(count=1)
    tell()
    assert AMBUSH not in vale.prompt()


def test_an_encounter_waits_for_an_ordinary_turn(vale, call, tell, db, always):  # noqa: F811
    tell(travel=go("W", 1))
    waiting = Journeys(count=1, waiting=AMBUSH)
    talk(vale)
    assert AMBUSH not in vale.prompt() and world_service.read_journeys(db) == waiting
    vale.answer("You sleep.")
    rest = {"client_turn_id": "turn-rest", "kind": "long_rest", "narrate": True}
    response = call("POST", "/rest", rest)
    assert response["status"] == "complete"
    assert AMBUSH not in vale.prompt() and world_service.read_journeys(db) == waiting
    db.execute("UPDATE campaign_state SET in_combat = 1")
    tell(in_combat=False)
    assert AMBUSH not in vale.prompt() and world_service.read_journeys(db) == waiting
    vale.provider.replies = [vale.completion("")]
    assert vale.play("turn-fail").status_code == 502
    assert world_service.read_journeys(db) == waiting
    vale.answer("They attack.")
    assert vale.play("turn-fail").status_code == 200
    assert AMBUSH in vale.prompt() and world_service.read_journeys(db).waiting is None


def test_an_encounter_that_does_not_fit_goes_on_waiting(vale, tell, db, always):  # noqa: F811
    tell(travel=go("W", 1))
    vale.client.patch("/api/settings", json={"context_tokens": 2048})
    tell()
    assert AMBUSH not in vale.prompt()
    assert world_service.read_journeys(db).waiting == AMBUSH


def test_regenerating_cannot_change_the_roll(vale, tell, db):  # noqa: F811
    bible = json.loads(bible_service.read(db).to_json())
    texts = [{"text": f"Meeting {n}", "weight": 1 + n % 3} for n in range(20)]
    bible["locations"][0]["encounters"] = texts
    db.execute("UPDATE campaign_meta SET value = ? WHERE key = 'bible'", (json.dumps(bible),))
    results = []
    for number in range(1, 13):
        tell(travel=go("W" if number % 2 else "E", 1))
        first = world_service.read_journeys(db)
        body = {"client_turn_id": f"again-{number:04}"}
        url = f"{vale.url}/turn-{number:04}/regenerate"
        response = vale.client.post(url, json=body)
        assert response.status_code == 200, response.text
        assert world_service.read_journeys(db) == first and first.count == number
        results.append(first.waiting)
    assert None in results and len(set(results)) > 2


def test_about_three_journeys_of_ten_have_an_encounter(vale, db):
    atlas = world_service.read_atlas(db)
    here = atlas.find_start(None)
    bible = bible_service.read(db)
    common = Encounter(text="Common", weight=9)
    bible.locations[0].encounters = [common, Encounter(text="Rare", weight=1)]
    chosen = []
    with transaction(db):
        bible_service.write(db, bible)
        for _ in range(1000):
            world_service.write_journeys(
                db, world_service.read_journeys(db).model_copy(update={"waiting": None})
            )
            world_authored.roll_encounter(db, atlas, here)
            chosen.append(world_service.read_journeys(db).waiting)
    assert 250 < sum(item is not None for item in chosen) < 350
    assert 0 < chosen.count("Rare") * 4 < chosen.count("Common")


def test_undo_takes_back_the_journey_without_a_warning(vale, call, tell, db, always):  # noqa: F811
    tell(travel=go("W", 1))
    tell()
    with transaction(db):
        world_service.write_journeys(db, Journeys(count=9))
    assert call("GET", "/state")["undo"]["warning"] is None
    vale.client.post(f"{vale.url}/turn-0002/undo", json={})
    assert world_service.read_journeys(db) == Journeys(count=1, waiting=AMBUSH)
    vale.client.post(f"{vale.url}/turn-0001/undo", json={})
    assert world_service.read_journeys(db) == Journeys()


def test_encounters_without_a_map_are_warned_about(client):
    town = {"name": "Town", "encounters": [{"text": "Thieves"}]}
    found = check(client, draft(locations=[town], start={"location": "Town"}))["warnings"]
    assert paths(found) == ["locations.0.encounters"] and found[0]["spoiler"]
    found = check(client, blueprint())["warnings"]
    assert not [path for path in paths(found) if "encounters" in path]


# --- Secrets, files and older campaigns --------------------------------------


def test_nothing_hidden_reaches_the_player_or_the_log(vale, tell, db, always, caplog):  # noqa: F811
    caplog.set_level("INFO")
    tell(travel=go("W", 4))
    assert world_service.read_journeys(db).waiting == AMBUSH
    for path in ("", "/state", "/turns", "/journal", "/summary", "/world?radius=20", "/log"):
        response = vale.client.get(f"{CAMPAIGNS}/{vale.slug}{path}")
        assert response.status_code == 200 and SECRET not in response.text, path
    talk(vale, "What waits for us?")
    assert SECRET not in vale.prompt() and SECRET not in caplog.text


def test_a_generated_name_is_never_that_of_a_hidden_place(client):
    plain = client.post(CAMPAIGNS, json={"display_name": "Plain", "seed": 42}).json()["slug"]
    shown = client.get(f"{CAMPAIGNS}/{plain}/world").json()["map"]
    name = next(item["name"] for item in shown["landmarks"] if item["distance"] > 0)
    hidden = [{"name": name, "known": False, "map": go("E", 30)}]
    slug = make(client, draft(locations=hidden, start={"seed": 42}))["slug"]
    assert name not in names(client.get(f"{CAMPAIGNS}/{slug}/world").json()["map"])


def test_a_zip_keeps_the_journeys_and_checks_them(vale, tell, db, always, settings):  # noqa: F811
    tell(travel=go("E", 4))
    url = f"{CAMPAIGNS}/{vale.slug}/export"
    copy = vale.client.post(f"{CAMPAIGNS}/import", content=vale.client.get(url).content).json()
    with open_db(campaign_db_path(settings, copy["slug"])) as other:
        assert world_service.read_parts(other) == world_service.read_parts(db)
    for value in ("not json", '{"count": -1}'):
        db.execute("UPDATE world_journeys SET data = ?", (value,))
        content = vale.client.get(url).content
        assert vale.client.post(f"{CAMPAIGNS}/import", content=content).status_code == 422


def test_another_world_forgets_the_journeys(vale, call, tell, db, always):  # noqa: F811
    tell(travel=go("W", 1))
    call("POST", "/world", {"replace": True}, status=201)
    assert world_service.read_journeys(db) == Journeys()
    tell(travel=go("W", 1), new_landmarks=[CELLAR])
    assert world_service.read_journeys(db) == Journeys()


def test_older_campaigns_learn_which_places_are_the_authors(tmp_path):
    path = tmp_path / "campaign.db"
    migrate(path, CAMPAIGN_MIGRATIONS[:16], create=True)
    here = {"kind": "town", "q": 0, "r": 0}
    places = [
        {"name": "Town", "known": True, **here},
        {"name": "Lair", "known": False, **here},
        {"name": "Mill", "known": True, **here},
    ]
    layout = {"start": {"q": 0, "r": 0}, "places": places, "regions": [], "terrain": []}
    # The mill has a new name, and the rest were not made by the author.
    rows = [("Town", "generated"), ("Old Mill", "generated"), ("Ashford", "generated"), ("X", "dm")]
    with open_db(path) as conn:
        conn.execute(
            "INSERT INTO campaign_meta VALUES ('world_layout', ?)", (json.dumps(layout),)
        )
        conn.executemany(
            """
            INSERT INTO world_landmarks (name, name_key, kind, q, r, source)
            VALUES (?, lower(?), 'town', 0, 0, ?)
            """,
            [(name, name, source) for name, source in rows],
        )
    migrate_campaign(path)
    with open_db(path) as conn:
        origins = [item.origin for item in world_service.read_landmarks(conn)]
        assert origins == ["Town", "Mill", "", ""]
        assert world_service.read_journeys(conn) == Journeys()


def test_snapshots_from_before_can_be_undone(vale, tell, view, db):  # noqa: F811
    tell(travel=go("E", 4))
    for column in ("state_before", "state_after"):
        state = json.loads(db.execute(f"SELECT {column} FROM turns").fetchone()[0])
        del state["journeys"]
        for item in state["landmarks"]:
            del item["origin"]
        db.execute(f"UPDATE turns SET {column} = ?", (json.dumps(state),))
    assert vale.client.post(f"{vale.url}/turn-0001/undo", json={}).status_code == 204
    assert CAVE not in names(view())
    found = {item.name: item.origin for item in world_service.read_landmarks(db)}
    assert (found["Town"], found["Mill"]) == ("Town", "Mill")
