"""Campaign blueprints: the file format, the presets, and making a campaign from one."""

from __future__ import annotations

import json

import pytest

from app.db.campaign_db import campaign_db_path
from app.db.connection import open_db
from app.schemas.blueprint import MAX_BYTES
from app.services import bible_service, blueprint_service, notebook_service
from tests.test_notebook import PLAN

API = "/api/blueprints"
CAMPAIGNS = "/api/campaigns"
SECRET = "zqxsecret"
ABILITIES = {"STR": 8, "DEX": 14, "CON": 13, "INT": 10, "WIS": 12, "CHA": 15}
HERO = {"name": "Örjan", "class_name": "Bard", "abilities": ABILITIES}
MAIN = {"truth": f"{SECRET} truth", "hook": f"{SECRET} hook"}
CLOCK = {"title": f"{SECRET} flood", "goal": f"{SECRET} drown", "steps": [f"{SECRET} sign"]}
HIDDEN = {"title": f"{SECRET} bell", "hook": f"{SECRET} rings", "truth": f"{SECRET} why"}


def draft(**parts):
    head = {"format": "rpg-engine-campaign", "schema_version": 1}
    return {**head, "metadata": {"title": "Veleria"}, **parts}


def full():
    """Something in every part, with a secret wherever there is one."""
    return draft(
        premise="Fog",
        setting={"summary": "A coast", "cosmology": f"{SECRET} gods"},
        locations=[
            {"name": "Coast", "type": "region", "map": {"terrain": "coast", "radius": 3}},
            {
                "name": "Hamn",
                "type": "settlement",
                "parent": "coast",
                "secret": f"{SECRET} cellar",
                "rumors": [{"text": "Bells", "truth": f"{SECRET} smugglers"}],
            },
            {
                "name": f"{SECRET} cave",
                "known": False,
                "map": {"kind": "cave", "from": "Hamn", "direction": "NE", "distance": 2},
            },
        ],
        factions=[{"name": "Council", "hidden_agenda": f"{SECRET} agenda", "leaders": ["Ada"]}],
        npcs=[
            {
                "name": "Ada",
                "role": "Smith",
                "public": "Kind",
                "known": True,
                "disposition": "friendly",
                "secrets": {"motive": f"{SECRET} motive"},
            },
            {"name": f"{SECRET} Ebb", "disposition": "hostile"},
        ],
        story={
            "main": MAIN,
            "acts": [
                {"title": "One", "reveals": [f"{SECRET} a", f"{SECRET} b"]},
                {"title": "Two", "reveals": [f"{SECRET} c"]},
            ],
            "clocks": [CLOCK],
            "side_quests": [
                {"title": "Light", "hook": "Light it", "truth": f"{SECRET} bait", "known": True},
                HIDDEN,
            ],
        },
        players={"backstory_ties": [{"text": "A letter", "for": "a cleric"}]},
        start={"location": "Hamn", "terrain": "coast"},
    )


def check(client, blueprint):
    response = client.post(f"{API}/validate", json=blueprint)
    assert response.status_code == 200, response.text
    return response.json()


def paths(issues):
    return [item["path"] for item in issues]


def make(client, blueprint, *, status=201, **options):
    response = client.post(f"{API}/apply", json={"blueprint": blueprint, **options})
    assert response.status_code == status, response.text
    return response.json()


def assert_nothing_was_made(client, settings):
    assert client.get(CAMPAIGNS).json() == []
    assert list(settings.campaigns_dir.iterdir()) == []
    assert list(settings.tmp_dir.iterdir()) == []


# --- The format --------------------------------------------------------------


def test_only_a_title_is_needed_and_the_rest_is_filled_in(client):
    review = check(client, draft())
    assert (review["errors"], review["warnings"]) == ([], [])
    assert review["blueprint"]["content_rating"] == "general"
    assert review["blueprint"]["story"]["main"] is None
    # Checking what was filled in changes nothing more.
    assert check(client, review["blueprint"]) == review
    assert check(client, draft(story=None)) == review


def test_a_full_file_survives_with_its_names_for_fields(client):
    review = check(client, full())
    assert (review["errors"], review["warnings"]) == ([], [])
    locations = review["blueprint"]["locations"]
    assert locations[2]["map"]["from"] == "Hamn" and locations[1]["map"] is None
    assert review["blueprint"]["players"]["backstory_ties"][0]["for"] == "a cleric"
    assert check(client, review["blueprint"]) == review


@pytest.mark.parametrize(
    "parts",
    [
        {"metadata": {"title": " "}},
        {"format": "other"},
        {"schema_version": 0},
        {"content_rating": "extreme"},
        {"openrouter_api_key": "sk-1"},
        {"style_profile": {"comfyui_workflow": "{}"}},
        {"style_profile": {"steps": 0}},
        {"npcs": [{"name": "Ada", "voice": "x" * 501}]},
        {"locations": [{"name": "Hamn", "map": {"distance": 41}}]},
        {"locations": [{"name": "Hamn", "map": {"terrain": "lava"}}]},
        {"locations": [{"name": "Hamn", "map": {"at": {"q": 1}}}]},
        {"players": {"classes": {"mode": "forbid", "names": ["Jester"]}}},
        {"story": {"main": MAIN, "acts": [{"title": "One", "reveals": ["\x1f"]}]}},
    ],
)
def test_invalid_files_are_refused_instead_of_cut(client, parts):
    assert client.post(f"{API}/validate", json=draft(**parts)).status_code == 422


def test_files_from_a_newer_app_say_so(client):
    response = client.post(f"{API}/validate", json=draft(schema_version=2, new_part={}))
    assert "newer version" in response.json()["error"]["message"]


def test_an_exact_place_can_be_imported(client):
    pin = {"at": {"q": -4, "r": 9}, "terrain": "swamp"}
    review = check(client, draft(locations=[{"name": "Hamn", "map": pin}]))
    assert review["errors"] == []
    assert review["blueprint"]["locations"][0]["map"]["at"] == {"q": -4, "r": 9}


def test_a_file_has_a_largest_size(client):
    text = "å" * 1500
    people = [{"name": f"N{n}", "public": text, "appearance": text} for n in range(100)]
    raw = json.dumps(draft(npcs=people), ensure_ascii=False).encode()
    # Below the limit for any request, so that this is about the file.
    assert MAX_BYTES < len(raw) < 1024 * 1024
    headers = {"Content-Type": "application/json"}
    response = client.post(f"{API}/validate", content=raw, headers=headers)
    assert response.status_code == 413


# --- Whether it fits together ------------------------------------------------


@pytest.mark.parametrize(
    ("parts", "path"),
    [
        ({"npcs": [{"name": "Ada"}, {"name": "ADA"}]}, "npcs.1.name"),
        ({"npcs": [{"name": "\u2003x"}, {"name": "x"}]}, "npcs.1.name"),
        ({"locations": [{"name": "A", "parent": "a"}]}, "locations.0.parent"),
        (
            {"locations": [{"name": "A", "parent": "B"}, {"name": "B", "parent": "A"}]},
            "locations.1.parent",
        ),
        (
            {"locations": [{"name": "A", "map": {"from": "A", "direction": "N", "distance": 1}}]},
            "locations.0.map.from",
        ),
        (
            {"faction_relations": [{"between": ["A", "a"]}]},
            "faction_relations.0.between",
        ),
        (
            {"faction_relations": [{"between": ["A", "B"]}, {"between": ["B", "A"]}]},
            "faction_relations.1.between",
        ),
        ({"story": {"main": {"truth": "x"}}}, "story.main.hook"),
        ({"story": {"clocks": [{"title": "Flood", "goal": "x"}]}}, "story.clocks.0.steps"),
        ({"story": {"side_quests": [{"title": "Bell", "hook": "x"}]}}, "story.side_quests.0.truth"),
        ({"players": {"classes": {"mode": "allow"}}}, "players.classes.names"),
    ],
)
def test_errors_keep_a_campaign_from_being_made(client, settings, parts, path):
    assert path in paths(check(client, draft(**parts))["errors"])
    answer = make(client, draft(**parts), status=422)
    assert answer["error"]["code"] == "invalid_blueprint" and path in answer["error"]["message"]
    assert_nothing_was_made(client, settings)


@pytest.mark.parametrize(
    ("parts", "path"),
    [
        ({"start": {"location": "Nowhere"}}, "start.location"),
        ({"locations": [{"name": "A"}]}, "start.location"),
        ({"locations": [{"name": "A", "parent": "Gone"}]}, "locations.0.parent"),
        (
            {"locations": [{"name": "A", "type": "region", "parent": "B"}, {"name": "B"}]},
            "locations.0.parent",
        ),
        ({"locations": [{"name": "A", "map": {"direction": "N"}}]}, "locations.0.map"),
        ({"locations": [{"name": "A", "map": {"radius": 2}}]}, "locations.0.map.radius"),
        ({"factions": [{"name": "A", "leaders": ["Gone"]}]}, "factions.0.leaders.0"),
        ({"npcs": [{"name": "Ada", "factions": ["Gone"]}]}, "npcs.0.factions.0"),
        ({"content_rating": "explicit", "npcs": [{"name": "Ada"}]}, "npcs.0.age"),
        ({"story": {"acts": [{"title": "One"}]}}, "story.main"),
        ({"story": {"main": MAIN}}, "story.acts"),
    ],
)
def test_warnings_block_nothing(client, parts, path):
    review = check(client, draft(**parts))
    assert review["errors"] == [] and path in paths(review["warnings"])
    make(client, draft(**parts), confirm_mature=True)


def test_issues_about_hidden_things_are_marked(client):
    npcs = [{"name": "Ada", "known": True, "location": "X"}, {"name": "Ebb", "location": "X"}]
    warnings = check(client, draft(npcs=npcs))["warnings"]
    assert [item["spoiler"] for item in warnings] == [False, True]


# --- Presets -----------------------------------------------------------------


def test_presets_are_listed_without_their_contents(client):
    listed = client.get(API).json()
    assert [item["id"] for item in listed] == ["the_dark_lighthouse", "the_glass_caravan"]
    fields = {"id", "title", "author", "summary", "tags", "language", "content_rating"}
    assert all(item.keys() == fields for item in listed)


@pytest.mark.parametrize("preset", ["the_dark_lighthouse", "the_glass_caravan"])
def test_presets_have_no_problems_and_can_be_played(client, preset):
    blueprint = client.get(f"{API}/{preset}").json()
    review = check(client, blueprint)
    assert (review["errors"], review["warnings"]) == ([], [])
    made = make(client, blueprint, characters=[HERO])
    assert (made["display_name"], made["mature"]) == (blueprint["metadata"]["title"], False)


@pytest.mark.parametrize("preset", ["gone", "..%2F..%2Fsrd_5e", "THE_DARK_LIGHTHOUSE"])
def test_unknown_presets_are_not_found(client, preset):
    assert client.get(f"{API}/{preset}").status_code == 404


def test_everything_needs_a_session(anon):
    assert anon.get(API).status_code == 401
    assert anon.get(f"{API}/the_dark_lighthouse").status_code == 401
    assert anon.post(f"{API}/validate", json=draft()).status_code == 401
    assert anon.post(f"{API}/map", json=draft()).status_code == 401
    assert anon.post(f"{API}/apply", json={"blueprint": draft()}).status_code == 401


# --- Making a campaign -------------------------------------------------------


def test_each_part_goes_where_it_belongs(client, settings):
    made = make(client, full(), characters=[HERO])
    assert (made["display_name"], made["description"]) == ("Veleria", "Fog")
    state = client.get(f"{CAMPAIGNS}/{made['slug']}/state").json()
    assert [(npc["name"], npc["note"]) for npc in state["npcs"]] == [("Ada", "Smith. Kind")]
    assert [(r["name"], r["score"]) for r in state["relationships"]] == [("Ada", 4)]
    assert [(q["title"], q["note"]) for q in state["quests"]] == [("Light", "Light it")]
    assert [item["name"] for item in state["characters"]] == ["Örjan"]
    with open_db(campaign_db_path(settings, made["slug"])) as db:
        notebook, bible = notebook_service.read(db), bible_service.read(db)
    assert [item.text for item in notebook.main.reveals] == [f"{SECRET} {x}" for x in "abc"]
    assert [plot.title for plot in notebook.side_plots] == [HIDDEN["title"]]
    # Fewer steps than the Dungeon Master has to plan are fine from an author.
    assert [threat.steps for threat in notebook.threats] == [CLOCK["steps"]]
    ids = [notebook.main.id, *(r.id for r in notebook.main.reveals)]
    ids += [item.id for item in (*notebook.side_plots, *notebook.threats)]
    assert len(set(ids)) == len(ids) and max(ids) < notebook.next_id
    assert json.loads(bible.to_json()) == check(client, full())["blueprint"]


def test_nothing_secret_reaches_the_player(client):
    slug = make(client, full(), characters=[HERO])["slug"]
    for path in ("", "/state", "/turns", "/journal", "/summary", "/world", "/log"):
        response = client.get(f"{CAMPAIGNS}/{slug}{path}")
        assert response.status_code == 200 and SECRET not in response.text


@pytest.mark.parametrize("rating", ["nsfw", "explicit"])
def test_a_file_cannot_turn_on_mature_content_by_itself(client, settings, rating):
    blueprint = draft(content_rating=rating)
    assert make(client, blueprint, status=409)["error"]["code"] == "mature_not_confirmed"
    assert_nothing_was_made(client, settings)
    assert make(client, blueprint, confirm_mature=True)["mature"] is True
    # Nor does the confirmation turn it on without the rating.
    assert make(client, draft(), confirm_mature=True)["mature"] is False


@pytest.mark.parametrize(
    ("limit", "allowed"),
    [
        ({"mode": "any", "names": ["Wizard"]}, True),
        ({"mode": "allow", "names": ["Bard"]}, True),
        ({"mode": "allow", "names": ["Wizard"]}, False),
        ({"mode": "forbid", "names": ["Bard"]}, False),
    ],
)
def test_class_limits_are_enforced(client, settings, limit, allowed):
    blueprint = draft(players={"classes": limit})
    make(client, blueprint, characters=[HERO], status=201 if allowed else 422)
    if not allowed:
        assert_nothing_was_made(client, settings)


def test_a_failure_leaves_nothing_behind(client, settings):
    cast = draft(npcs=[{"name": "örjan"}])
    make(client, cast, characters=[HERO], status=409)
    make(client, full(), characters=[HERO, HERO | {"name": "ÖRJAN"}], status=409)
    assert_nothing_was_made(client, settings)


# --- The first turn ----------------------------------------------------------


@pytest.fixture
def planning():
    """Use the real planning here."""


@pytest.fixture
def play(game):
    """Play a first turn in a campaign made from a blueprint. Returns the requests sent."""

    def first_turn(blueprint):
        slug = make(game.client, blueprint)["slug"]
        reply = game.provider.reply
        game.provider.requests.clear()
        if not blueprint["story"].get("main"):
            game.provider.replies = [game.completion(json.dumps(PLAN))]
        body = {"client_turn_id": "turn-0001", "text": "I look around"}
        response = game.client.post(f"{CAMPAIGNS}/{slug}/turns", json=body)
        assert response.status_code == 200, response.text
        assert game.provider.reply is reply
        return slug, len(game.provider.requests)

    return first_turn


def test_a_written_plot_is_not_planned_again(game, play):
    _, requests = play(full())
    assert requests == 1
    assert f"{SECRET} truth" in game.prompt() and f"{SECRET} a" in game.prompt()
    assert f"{SECRET} b" not in game.prompt()


def test_planning_a_missing_plot_keeps_what_was_written(play, settings):
    slug, requests = play(draft(story={"clocks": [CLOCK], "side_quests": [HIDDEN]}))
    assert requests == 2
    with open_db(campaign_db_path(settings, slug)) as db:
        notebook = notebook_service.read(db)
    assert notebook.main.truth == PLAN["main"]["truth"]
    assert notebook.side_plots[0].title == HIDDEN["title"] and len(notebook.side_plots) == 4
    assert notebook.threats[0].title == CLOCK["title"] and len(notebook.threats) == 2


# --- Zip files ---------------------------------------------------------------


def test_the_bible_follows_the_campaign_and_is_checked(client, settings):
    slug = make(client, full())["slug"]
    url = f"{CAMPAIGNS}/{slug}/export"
    copy = client.post(f"{CAMPAIGNS}/import", content=client.get(url).content).json()
    paths_ = [campaign_db_path(settings, name) for name in (slug, copy["slug"])]
    with open_db(paths_[0]) as one, open_db(paths_[1]) as other:
        assert bible_service.read(other) == bible_service.read(one)
        twice = draft(npcs=[{"name": "Ada"}, {"name": "ada"}])
        for value in ("{}", "not json", json.dumps(twice)):
            one.execute("UPDATE campaign_meta SET value = ? WHERE key = 'bible'", (value,))
            answer = client.post(f"{CAMPAIGNS}/import", content=client.get(url).content)
            assert answer.status_code == 422, value


def test_presets_are_found_where_releases_bundle_them():
    # The release only includes app/data, templates and static.
    assert blueprint_service.PRESETS_DIR.parts[-3:] == ("app", "data", "campaigns")
