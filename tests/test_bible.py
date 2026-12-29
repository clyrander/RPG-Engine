"""The campaign bible in the prompts: what every turn, a scene, the plan and pictures get."""

from __future__ import annotations

import base64
import json

import httpx
import pytest

from app.schemas.blueprint import Blueprint
from app.services import bible_brief, prompt_service
from tests.test_blueprints import CAMPAIGNS, SECRET, draft, make
from tests.test_notebook import PLAN

LINE, VEIL = "Harm to horses", "Surgery"
PNG = b"\x89PNG\r\n\x1a\n" + b"pixels"


def written(**parts):
    """A campaign with a plot, so that a turn takes one request."""
    values = {
        "tone": {"description": "Slow dread", "lines": [LINE], "veils": [VEIL]},
        "setting": {
            "summary": "A cold shore",
            "magic": "Magic sings",
            "history": [{"era": "The Long Night", "text": "No sun for a year"}],
        },
        "locations": [
            {"name": "Coast", "type": "region", "description": "Grey cliffs"},
            {
                "name": "Hamn",
                "type": "settlement",
                "parent": "Coast",
                "mood": "Tired town",
                "secret": f"{SECRET} cellar",
            },
            {"name": "Emberfall", "type": "settlement", "mood": "Loud town"},
            {"name": "Undertow", "known": False, "description": f"{SECRET} flooded"},
        ],
        "factions": [
            {
                "name": "Council",
                "public_front": "Merchants",
                "hidden_agenda": f"{SECRET} agenda",
                "headquarters": "Hamn",
            },
            {"name": "Tidebound", "public_front": "Pilgrims"},
        ],
        "faction_relations": [
            {
                "between": ["Council", "Tidebound"],
                "stance": "rival",
                "note": "Old grudge",
                "secret": f"{SECRET} bargain",
            }
        ],
        "npcs": [
            {
                "name": "Odila",
                "role": "Mayor",
                "known": True,
                "voice": "Short sentences",
                "location": "Hamn",
                "secrets": {"betrayal": f"{SECRET} bait"},
            },
            {"name": "Tomas", "role": "Keeper", "public": "Vanished", "location": "Undertow"},
            {"name": "Brynja", "role": "Smith", "voice": "Booming", "location": "Emberfall"},
        ],
        "story": {"main": {"truth": "t", "hook": "h"}},
        "players": {"house_rules": "Crits explode", "starting_hook": "The last ship lands"},
        "start": {"location": "Hamn"},
    }
    return draft(**{**values, **parts})


@pytest.fixture
def planning():
    """Use the real planning here."""


@pytest.fixture
def table(game):
    """Make a campaign from a blueprint and play in it. Each turn returns its two prompts."""

    def sit_down(blueprint, **options):
        game.slug = make(game.client, blueprint, **options)["slug"]
        numbers = iter(range(1, 100))

        def play(text="I wait", answer="Fog.", *, ooc=False):
            game.answer(answer)
            body = {"client_turn_id": f"turn-{next(numbers):04}", "text": text, "ooc": ooc}
            response = game.client.post(f"{CAMPAIGNS}/{game.slug}/turns", json=body)
            assert response.status_code == 200, response.text
            messages = json.loads(game.provider.requests[-1].content)["messages"]
            return tuple(message["content"] for message in messages)

        return play

    return sit_down


# --- Every turn --------------------------------------------------------------


def test_every_turn_gets_the_core_and_the_boundaries(table):
    play = table(written())
    for ooc in (False, True, False):
        system, _ = play("I go far away", "Nothing here.", ooc=ooc)
        for text in ("Slow dread", "Crits explode", "A cold shore", "Magic sings", LINE, VEIL):
            assert text in system
        assert system.index("never appear") < system.index(LINE) < system.index(VEIL)
    # The system message stays the same, so that providers can cache it.
    assert play("I still wait", "Nothing.")[0] == play("And wait", "Nothing.")[0]


def test_campaigns_without_a_bible_get_nothing_new(game, planning):
    game.provider.replies = [game.completion(json.dumps(PLAN))]
    game.play()
    messages = json.loads(game.provider.requests[-1].content)["messages"]
    prompt = "".join(message["content"] for message in messages)
    for text in ("Campaign guide", "CAMPAIGN GUIDE", "SECRETS OF THIS SCENE", "boundaries"):
        assert text not in prompt


def test_the_opening_is_told_until_the_story_has_begun(table):
    play = table(written())
    assert "The last ship lands" in play("What is this?", ooc=True)[1]
    assert "The last ship lands\nThe story begins in Hamn." in play()[1]
    assert "HOW THE STORY BEGINS" not in play()[1]


# --- One scene ---------------------------------------------------------------


def test_the_scene_starts_where_the_story_does_and_follows_it(table):
    play = table(written())
    _, user = play()
    assert "Tired town" in user and "Grey cliffs" in user and "Loud town" not in user
    assert "Odila, Mayor, at Hamn" in user and "Short sentences" not in user
    # Still there when nobody says the name any more.
    for _ in range(3):
        _, user = play()
    assert "Tired town" in user
    play("I ride on", "You reach Emberfall at dusk.")
    for _ in range(3):
        _, user = play()
    assert "Loud town" in user and "Tired town" not in user


def test_people_and_history_are_told_when_mentioned(table):
    play = table(written())
    assert "No sun for a year" not in play()[1]
    _, user = play("I ask Odila about the Long Night")
    assert "Short sentences" in user and "No sun for a year" in user
    assert "Booming" not in user


def test_factions_come_with_their_places_people_and_relations(table):
    _, user = table(written())()
    public, _, secret = user.partition("SECRETS OF THIS SCENE")
    assert "Merchants" in public and "Council and Tidebound: rival" in public
    assert "Old grudge" in public and "Pilgrims" not in public
    assert f"{SECRET} agenda" in secret and f"{SECRET} bargain" in secret


# --- Secrets -----------------------------------------------------------------


def test_secrets_are_kept_apart_and_come_with_their_rules(table):
    play = table(written())
    system, user = play("I greet Odila")
    public, _, secret = user.partition("SECRETS OF THIS SCENE")
    assert SECRET not in public and SECRET not in system
    assert f"{SECRET} cellar" in secret and f"{SECRET} bait" in secret
    assert prompt_service.SCENE_SECRET_RULES in system


def test_people_who_are_not_met_and_hidden_places_are_secret(table):
    _, user = table(written())("I ask about Tomas and the Undertow")
    public, _, secret = user.partition("SECRETS OF THIS SCENE")
    # The player's own words come last.
    secret, _, _ = secret.partition("D20 ROLLS")
    assert "Tomas" not in public and "Undertow" not in public
    assert "Tomas, Keeper. The player has not met them" in secret
    assert f"{SECRET} flooded" in secret


def test_a_place_that_is_hidden_stays_so_through_who_is_there():
    npc = {"name": "Odila", "known": True, "location": "Undertow"}
    bible = Blueprint.model_validate(written(npcs=[npc]))
    options = {"met": set(), "places": set(), "current": ""}
    found = bible_brief.scene(bible, lambda name: 2 * (name == "Odila"), **options)
    assert "Undertow" not in "".join(found.public) and "Undertow" in "".join(found.secret)


def test_meeting_someone_makes_what_they_show_public(table, game):
    play = table(written())
    play()
    game.answer("Hello.", npc_updates=[{"name": "Tomas", "note": "Found"}])
    body = {"client_turn_id": "turn-meet", "text": "I search"}
    assert game.client.post(f"{CAMPAIGNS}/{game.slug}/turns", json=body).status_code == 200
    public, _, _ = play("I ask Tomas")[1].partition("SECRETS OF THIS SCENE")
    assert "Known for: Vanished" in public


def test_out_of_character_there_are_no_secrets(table):
    system, user = table(written())("Tell me the secrets of Odila", ooc=True)
    assert SECRET not in system + user and "SECRETS OF THIS SCENE" not in user
    assert prompt_service.SCENE_SECRET_RULES not in system


def test_nothing_secret_reaches_the_player_or_the_log(table, game, caplog):
    caplog.set_level("INFO")
    play = table(written())
    assert SECRET in play("I greet Odila")[1]
    for path in ("", "/state", "/turns", "/journal", "/summary", "/world", "/log"):
        response = game.client.get(f"{CAMPAIGNS}/{game.slug}{path}")
        assert response.status_code == 200 and SECRET not in response.text
    assert SECRET not in caplog.text


# --- A small context ---------------------------------------------------------


def test_boundaries_stay_when_the_rest_has_to_go(table, game):
    play = table(written())
    settings = game.client.patch("/api/settings", json={"context_tokens": 2048})
    assert settings.status_code == 200
    system, user = play("I greet Odila")
    assert LINE in system and VEIL in system
    # Secrets never stay without the rules for them.
    assert SECRET not in user and prompt_service.SCENE_SECRET_RULES not in system
    assert "Slow dread" not in system


def test_long_scenes_are_limited():
    people = [{"name": f"Guard {n}", "public": "x" * 1500, "known": True} for n in range(50)]
    bible = Blueprint.model_validate(draft(npcs=people))
    options = {"met": set(), "places": set(), "current": ""}
    found = bible_brief.scene(bible, lambda name: 1, **options)
    assert sum(map(len, found.public)) <= bible_brief.MAX_SCENE
    assert sum(map(len, bible_brief.outline(bible))) <= bible_brief.MAX_OUTLINE


# --- The plan and pictures ---------------------------------------------------


def test_the_plan_is_made_to_fit_the_bible(table, game):
    play = table(written(story={}))
    game.provider.requests.clear()
    game.provider.replies = [game.completion(json.dumps(PLAN))]
    play()
    request, _ = game.provider.requests
    system, user = (m["content"] for m in json.loads(request.content)["messages"])
    assert "preparing in secret" in system
    assert LINE in system and VEIL in system and "Slow dread" in system
    for text in (f"{SECRET} agenda", f"{SECRET} bait", f"{SECRET} flooded", "Brynja, Smith"):
        assert text in user


def test_pictures_get_the_boundaries_and_no_secrets(table, game):
    play = table(written())
    play("I greet Odila")
    changes = {"image_provider": "openrouter", "image_model": "some/image-model"}
    assert game.client.patch("/api/settings", json=changes).status_code == 200
    game.provider.replies = [game.completion(json.dumps({"scene_brief": {"setting": "harbour"}}))]
    game.provider.reply = game.completion("foggy harbour")
    game.provider.requests.clear()
    response = game.client.post(f"{CAMPAIGNS}/{game.slug}/turns/turn-0001/image-draft")
    assert response.status_code == 200, response.text
    assert len(game.provider.requests) == 2
    for request in game.provider.requests:
        sent = request.content.decode()
        assert LINE in sent and VEIL in sent and SECRET not in sent


@pytest.mark.parametrize("rating", ["sensitive", "nsfw"])
def test_a_blueprint_sets_the_rating_of_the_story(table, rating):
    system, _ = table(written(content_rating=rating), confirm_mature=True)()
    assert prompt_service.CONTENT_RULES[rating] in system
    # The boundaries say that they come first, and the limits have the last word.
    assert system.index("Content rating:") < system.index(LINE)
    assert system.endswith(prompt_service.CONTENT_LIMITS)
