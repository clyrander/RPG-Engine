"""Drafting parts of a blueprint with the LLM."""

from __future__ import annotations

import json
import logging

import httpx
import pytest

from app.schemas.blueprint import DraftRequest
from app.services import draft_prompt, draft_reply, prompt_service
from tests.test_blueprints import API, SECRET, check, draft, full, make

URL = f"{API}/generate"
FIRST = ["metadata", "premise", "tone", "setting", "locations", "factions", "start"]
SECOND = ["faction_relations", "npcs", "story", "players"]
WORLD = {
    "metadata": {"title": "Saltmarsh", "summary": "Fog", "tags": ["mystery"], "language": "sv"},
    "premise": "A town without light",
    "tone": {"description": "Slow dread"},
    "setting": {"summary": "A coast", "history": [{"era": "The Flood", "text": "It rose"}]},
    "locations": [
        {"name": "Coast", "type": "region"},
        {"name": "Hamn", "type": "Settlement", "parent": "Coast", "secret": "A cellar"},
        {"name": "Cave", "known": False, "parent": "Coast"},
    ],
    "factions": [{"name": "Council", "leaders": ["Ada"]}, {"name": "Cult", "influence": 9}],
    "start": {"location": "Hamn", "terrain": "coast"},
}
CAST = {
    "faction_relations": [{"between": ["Council", "Cult"], "stance": "war"}],
    "npcs": [{"name": "Ada", "age": 45, "known": True, "secrets": {"motive": "Gold"}}],
    "story": {
        "main": {"truth": "The sea wakes", "hook": "Cold oil"},
        "acts": [{"title": "One", "reveals": ["Fresh oil"]}],
        "clocks": [{"title": "Tide", "goal": "Flood", "steps": ["Salt", "Surf", "Sea"]}],
        "side_quests": [{"title": "Bell", "hook": "It rings", "truth": "Smugglers"}],
    },
    "players": {"backstory_ties": [{"text": "You know Ada", "for": "a smith"}]},
}


@pytest.fixture
def write(game):
    """Ask for sections with a given reply. Returns them, or the error."""

    def send(reply, blueprint=None, sections=("npcs",), *, status=200, **options):
        if isinstance(reply, dict):
            reply = game.completion(json.dumps({"draft": reply}))
        game.provider.reply = reply
        body = {"blueprint": blueprint or draft(), "sections": list(sections), **options}
        response = game.client.post(URL, json=body)
        assert response.status_code == status, response.text
        return response.json()["sections" if status == 200 else "error"]

    return send


def system_of(game):
    return json.loads(game.provider.requests[-1].content)["messages"][0]["content"]


def names(entries):
    return [entry["name"] for entry in entries]


# --- Quick -------------------------------------------------------------------


def test_two_requests_make_a_campaign_that_can_be_played(game, write):
    blank = {key: value for key, value in draft().items() if key != "metadata"}
    first = write(WORLD, blank, FIRST, pitch="A dark lighthouse")
    assert set(first) == set(FIRST)
    assert "A dark lighthouse" in game.prompt()
    blueprint = {**blank, **first}
    assert first["metadata"]["language"] == "sv"
    assert first["locations"][1]["type"] == "settlement"
    # What could not be read costs only itself.
    assert first["factions"][1]["influence"] == 3

    second = write(CAST, blueprint, SECOND, pitch="A dark lighthouse")
    assert set(second) == set(SECOND)
    prompt = game.prompt()
    assert "npcs: Ada" in prompt and "NAMED ELSEWHERE" in prompt and '"sv"' in system_of(game)
    assert second["npcs"][0]["age"] == "45"

    review = check(game.client, {**blueprint, **second})
    assert (review["errors"], review["warnings"]) == ([], [])
    make(game.client, review["blueprint"])


def test_only_what_was_asked_for_comes_back(write):
    assert set(write({**WORLD, **CAST}, sections=["npcs"])) == {"npcs"}



# --- What is already written -------------------------------------------------


def test_generate_fills_only_what_is_empty(game, write):
    blueprint = draft(setting={"summary": "Mine"}, npcs=[{"name": "Bo"}])
    reply = {"setting": {"summary": "Theirs", "magic": "Rare"}, "npcs": [{"name": "Ada"}]}
    found = write(reply, blueprint, ["setting", "npcs"])
    assert set(found) == {"setting"}
    assert (found["setting"]["summary"], found["setting"]["magic"]) == ("Mine", "Rare")
    asked = json.loads(system_of(game).split("each field:\n")[1].split("\n\n")[0])["draft"]
    assert "summary" not in asked["setting"] and "npcs" not in asked


def test_expand_adds_and_never_changes(write):
    mine = {"name": "Bo", "public": "Kind", "visual_tags": "red hat", "disposition": "hostile"}
    reply = [{"name": "BO", "public": "Cruel", "voice": "Low", "disposition": "allied"}]
    found = write({"npcs": [*reply, {"name": "Ada"}]}, draft(npcs=[mine]), mode="expand")["npcs"]
    assert names(found) == ["Bo", "Ada"]
    assert found[0].items() >= {**mine, "voice": "Low"}.items()


def test_regenerate_replaces_only_its_target(write):
    old = full()
    reply = {"npcs": [{"name": "Ada", "role": "Spy"}, {"name": "Cid"}], "premise": "Other"}
    found = write(reply, old, mode="regenerate")
    assert set(found) == {"npcs"} and names(found["npcs"]) == ["Ada", "Cid"]
    assert found["npcs"][0]["secrets"]["motive"] == ""
    # What the new version leaves out is gone, apart from what is never drafted.
    old["locations"][1]["map"] = PIN
    (place,) = write({"locations": [{"name": "Hamn"}]}, old, ["locations"], mode="regenerate")[
        "locations"
    ]
    assert (place["rumors"], place["secret"]) == ([], "") and pins([place]) == {"Hamn": PIN}


def test_one_entry_keeps_its_name_and_the_rest_stays(write):
    old = full()
    reply = {"npcs": [{"name": "Zed", "known": False, "role": "Spy"}]}
    found = write(reply, old, mode="regenerate", entry="npcs.0")["npcs"]
    assert names(found) == names(old["npcs"])
    # What the reply leaves out stays too.
    assert (found[0]["role"], found[0]["known"], found[0]["public"]) == ("Spy", True, "Kind")
    reply = {"story": {"clocks": [{"goal": "Storm"}]}}
    story = write(reply, old, ["story"], mode="regenerate", entry="story.clocks.0")["story"]
    assert story["clocks"][0]["goal"] == "Storm" and story["clocks"][0]["steps"]
    assert story["main"]["truth"] == f"{SECRET} truth" and len(story["acts"]) == 2


def test_the_name_and_a_chosen_land_stay(write):
    blueprint = draft(start={"terrain": "swamp", "seed": 7})
    reply = {"metadata": {"title": "Other", "summary": "New"}, "start": WORLD["start"]}
    found = write(reply, blueprint, ["metadata", "start"], mode="regenerate")
    assert (found["metadata"]["title"], found["metadata"]["summary"]) == ("Veleria", "New")
    assert found["start"] == {"location": "Hamn", "world": True, "terrain": "swamp", "seed": 7}


def test_what_is_the_players_own_choice_is_never_drafted(write):
    reply = {
        "tone": {"description": "Dark", "lines": ["x"], "veils": ["x"]},
        "players": {"starting_hook": "Rain", "house_rules": "x", "classes": {"mode": "allow"}},
        "content_rating": "explicit",
    }
    found = write(reply, sections=["tone", "players"])
    assert found["tone"] == {"description": "Dark", "lines": [], "veils": []}
    assert found["players"]["house_rules"] == "" and found["players"]["classes"]["mode"] == "any"



# --- Places on the map -------------------------------------------------------

PIN = {"kind": "tower", "direction": "NE", "distance": 2}


def pins(entries):
    """What is filled in of each place on the map."""
    return {
        item["name"]: item["map"] and {k: v for k, v in item["map"].items() if v is not None}
        for item in entries
    }


def test_new_places_can_be_put_on_the_map(game, write):
    reply = {
        "locations": [
            {"name": "Fen", "type": "region", "map": {"terrain": "Swamp", "radius": 4}},
            {"name": "Hamn", "map": {**PIN, "radius": 4, "from": "Fen"}},
            {"name": "Mill", "map": {**PIN, "radius": 4, "at": {"q": 1, "r": 1}}},
            {"name": "Inn", "map": {"kind": "", "terrain": "lava"}},
        ],
        "start": {"location": "Hamn"},
    }
    found = write(reply, sections=["locations", "start"])
    # The start is measured from nothing, and only a region has a radius.
    assert pins(found["locations"]) == {
        "Fen": {"terrain": "swamp", "radius": 4},
        "Hamn": {"kind": "tower"},
        "Mill": PIN,
        "Inn": None,
    }
    assert draft_prompt.MAP_RULES in system_of(game)
    review = check(game.client, draft(**found))
    assert (review["errors"], review["warnings"]) == ([], [])


@pytest.mark.parametrize(
    "options",
    [{"mode": "expand"}, {"mode": "regenerate"}, {"mode": "regenerate", "entry": "locations.0"}],
)
def test_a_place_on_the_map_is_never_moved(write, options):
    # Half a position is the author's too.
    for pin in (PIN, {"kind": "tower"}, {"at": {"q": 3, "r": -1}}):
        mine = draft(locations=[{"name": "Hamn", "map": pin}, {"name": "Mill"}])
        other = {"kind": "cave", "terrain": "swamp", "direction": "S", "distance": 9}
        reply = [{"name": n, "mood": "Calm", "map": other} for n in ("Hamn", "Mill")]
        found = write({"locations": reply}, mine, ["locations"], **options)["locations"]
        assert found[0]["mood"] == "Calm" and pins(found)["Hamn"] == pin
        assert pins(found)["Mill"] == (None if "entry" in options else other)


def test_an_entry_without_a_place_can_get_one(write):
    mine = draft(locations=[{"name": "Hamn"}])
    options = {"mode": "regenerate", "entry": "locations.0"}
    found = write({"locations": [{"map": PIN}]}, mine, ["locations"], **options)
    assert pins(found["locations"]) == {"Hamn": PIN}


def test_places_measured_in_a_circle_leave_the_map(game, write):
    mine = [{"name": "Hamn", "map": {**PIN, "from": "Mill"}}]
    reply = [
        {"name": "Mill", "map": {**PIN, "from": "Hamn"}},
        {"name": "A", "map": {**PIN, "from": "B"}},
        {"name": "B", "map": {**PIN, "from": "A"}},
    ]
    found = write({"locations": reply}, draft(locations=mine), ["locations"], mode="expand")
    placed = {name for name, pin in pins(found["locations"]).items() if pin}
    assert placed == {"Hamn"}
    assert check(game.client, draft(**found))["errors"] == []


def test_without_a_world_nothing_is_put_on_the_map(game, write):
    blueprint = draft(start={"world": False})
    reply = {"locations": [{"name": "Hamn", "map": PIN}]}
    assert pins(write(reply, blueprint, ["locations"])["locations"]) == {"Hamn": None}
    assert draft_prompt.MAP_RULES not in system_of(game)


# --- Replies that are not quite right ----------------------------------------


def test_long_texts_are_shortened_where_a_sentence_ends():
    assert draft_reply.shorten("One two. Three four.", 12) == "One two."
    assert draft_reply.shorten("alpha beta gamma", 12) == "alpha beta"
    for text in ("word " * 200, "x" * 900):
        short = draft_reply.shorten(text, 500)
        assert len(short) <= 500 and short.endswith("…")


def test_a_reply_is_made_to_fit(write):
    npcs = [
        {"name": "Ada", "voice": "Low. " * 200, "factions": ["A"] * 9, "disposition": "odd"},
        {"name": "ada"},
        {"role": "Nobody"},
        "nonsense",
        {"name": "Bo", "unknown": 1, "visual_tags": "x", "secrets": "none", "role": None},
    ]
    ada, bo = write({"npcs": npcs})["npcs"]
    assert len(ada["voice"]) <= 500 and ada["voice"].endswith("Low.")
    assert len(ada["factions"]) == 8 and ada["disposition"] == "neutral"
    assert (bo["name"], bo["visual_tags"], bo["role"]) == ("Bo", "x", "")


def test_nothing_drafted_keeps_a_campaign_from_being_made(game, write):
    reply = {
        "locations": [{"name": "A", "parent": "B"}, {"name": "B", "parent": "A"}],
        "faction_relations": [{"between": ["A", "a"]}, {"between": ["A"]}],
        "story": {
            "main": {"truth": "Only this"},
            "acts": [{"title": "One"}],
            "clocks": [{"title": "Tide"}],
            "side_quests": [{"title": "Bell"}],
        },
    }
    found = write(reply, sections=["locations", "faction_relations", "story"])
    assert set(found) == {"locations", "story"}
    assert (found["story"]["main"], found["story"]["clocks"]) == (None, [])
    assert check(game.client, draft(**found))["errors"] == []


def cut_off(content):
    choice = {"message": {"content": content}, "finish_reason": "length"}
    return httpx.Response(200, json={"choices": [choice]})


def test_failures_say_so_and_repeat_nothing(game, write, caplog):
    caplog.set_level(logging.DEBUG)
    good = json.dumps({"draft": {"npcs": [{"name": SECRET}]}})
    replies = [
        cut_off(good),
        game.completion(f"I would rather write about {SECRET}"),
        game.completion(good[:-4]),
        game.completion(json.dumps({"npcs": [{"name": SECRET}]})),
        {"premise": SECRET},
        {"npcs": [{"role": SECRET}]},
    ]
    for reply in replies:
        error = write(reply, status=502)
        assert error["code"] == "llm_error" and SECRET not in error["message"]
    assert SECRET not in caplog.text


def test_a_list_never_grows_past_its_limit(write):
    mine = [{"name": f"F{n}"} for n in range(39)]
    reply = {"factions": [{"name": "New"}, {"name": "Newer"}]}
    found = write(reply, draft(factions=mine), ["factions"], mode="expand")["factions"]
    assert names(found) == [*names(mine), "New"]


# --- Before anything is billed -----------------------------------------------


@pytest.mark.parametrize(
    ("options", "status"),
    [
        ({"sections": []}, 422),
        ({"sections": ["npcs", "npcs"]}, 422),
        ({"sections": ["style_profile"]}, 422),
        ({"entry": "npcs.0"}, 422),
        ({"entry": "npcs.0", "mode": "regenerate", "sections": ["story"]}, 422),
        ({"entry": "npcs.x", "mode": "regenerate"}, 422),
        ({"pitch": "x" * 4001}, 422),
        ({"entry": "npcs.4", "mode": "regenerate"}, 404),
        ({"sections": ["premise"], "blueprint": draft(premise="Fog")}, 409),
        ({"blueprint": draft(content_rating="nsfw")}, 409),
        ({"blueprint": draft(content_rating="explicit")}, 409),
    ],
)
def test_requests_are_checked_first(game, options, status):
    body = {"blueprint": draft(), "sections": ["npcs"], **options}
    assert game.client.post(URL, json=body).status_code == status
    assert game.provider.requests == []


def test_consent_allows_a_mature_draft(game, write):
    write(CAST, draft(content_rating="nsfw"), confirm_mature=True)
    assert prompt_service.CONTENT_RULES["nsfw"] in system_of(game)


def test_a_session_and_a_model_are_needed(client, provider):
    body = {"blueprint": draft(), "sections": ["npcs"]}
    assert client.post(URL, json=body).status_code == 409
    client.cookies.clear()
    assert client.post(URL, json=body).status_code == 401
    assert provider.requests == []


def test_boundaries_stay_when_the_rest_has_to_go(game, write):
    places = [{"name": f"P{n}", "description": "fog " * 300} for n in range(40)]
    blueprint = draft(tone={"lines": ["No spiders"], "veils": ["Drowning"]}, locations=places)
    settings = f"{API[:4]}/settings"
    assert game.client.patch(settings, json={"context_tokens": 6000}).status_code == 200
    write(CAST, blueprint)
    system = system_of(game)
    assert "No spiders" in system and "Drowning" in system
    assert system.endswith(prompt_service.CONTENT_LIMITS)
    assert len(game.prompt()) < 14_000
    # Too small even for the rules, so that the server would have cut them.
    game.client.patch(settings, json={"context_tokens": 2048})
    before = len(game.provider.requests)
    error = write(CAST, blueprint, status=409, pitch="fog " * 1000)
    assert "context size" in error["message"] and len(game.provider.requests) == before


def test_the_plot_is_shown_to_what_builds_on_it():
    request = DraftRequest.model_validate({"blueprint": full(), "sections": ["players"]})
    _, user = draft_prompt.build(request)
    assert f"{SECRET} truth" in user["content"] and f"{SECRET} c" in user["content"]
