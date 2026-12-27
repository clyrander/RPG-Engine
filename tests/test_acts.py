"""The author's acts in play: milestones, failures, escalation, and what waits for later acts."""

from __future__ import annotations

import json

import pytest

from app.db.campaign_db import campaign_db_path
from app.db.connection import open_db
from app.services import memory_service, notebook_service, prompt_service, turn_service
from app.services.llm_parser import parse_reply
from tests.test_blueprints import API, CAMPAIGNS, MAIN, SECRET, check, draft, make, paths

# As long as they can be, as they must not be cut.
FAILURE = f"{SECRET} failure ".ljust(500, "x")
EFFECT = f"{SECRET} effect ".ljust(500, "y")
FIRST = {
    "title": f"{SECRET} Act One",
    "summary": f"{SECRET} fog\n\nand salt",
    "reveals": [f"{SECRET} clue 1"],
    "milestones": [
        {"text": f"{SECRET} stone 1", "if_failed": FAILURE},
        {"text": f"{SECRET} stone 2"},
    ],
    "escalation": {"trigger": f"{SECRET} trigger", "effect": EFFECT},
}
SECOND = {"title": f"{SECRET} Act Two", "reveals": [f"{SECRET} clue 2"]}
THIRD = {
    "title": f"{SECRET} Act Three",
    "reveals": [f"{SECRET} clue 3"],
    "milestones": [{"text": f"{SECRET} stone 3"}],
}
ENDING = f"{SECRET} ending"
REACHED = [{"id": 1, "status": "reached"}, {"id": 2, "status": "reached"}]


def story(*acts):
    return draft(story={"main": {**MAIN, "endings": [ENDING]}, "acts": list(acts)})


@pytest.fixture
def planning():
    """Use the real planning here. With a written plot it asks for nothing."""


@pytest.fixture
def table(game):
    """Make a campaign with acts and play in it. Each turn returns the prompt it was sent."""

    def sit_down(*acts):
        game.slug = make(game.client, story(*acts))["slug"]
        numbers = iter(range(1, 100))

        def play(*, ooc=False, **update):
            reply = {"messages": [{"text": "Fog."}], "state_changes": {}, "dm_notebook": update}
            game.provider.reply = game.completion(json.dumps(reply))
            before = len(game.provider.requests)
            body = {"client_turn_id": f"turn-{next(numbers):04}", "text": "I wait", "ooc": ooc}
            response = game.client.post(f"{CAMPAIGNS}/{game.slug}/turns", json=body)
            assert response.status_code == 200, response.text
            # The turn comes first, as a summary may be asked for after it.
            messages = json.loads(game.provider.requests[before].content)["messages"]
            return "\n".join(message["content"] for message in messages)

        return play

    return sit_down


@pytest.fixture
def notebook(game, settings):
    def read():
        with open_db(campaign_db_path(settings, game.slug)) as db:
            return notebook_service.read(db)

    return read


def clue(notebook, number):
    return [notebook().main.reveals[number - 1].id]


def facts(notebook):
    return [fact.text for fact in notebook().facts]


# --- Milestones --------------------------------------------------------------


def test_only_the_current_act_is_shown(table):
    prompt = table(FIRST, SECOND, THIRD)()
    assert prompt_service.ACT_RULES in prompt
    assert f"{SECRET} Act One. {SECRET} fog and salt" in prompt
    for text in ("clue 1", "stone 1", "stone 2", "trigger"):
        assert f"{SECRET} {text}" in prompt
    for text in ("failure", "effect", "Act Two", "clue 2", "stone 3", "ending"):
        assert f"{SECRET} {text}" not in prompt


def test_an_act_ends_when_every_milestone_is_settled(table, notebook):
    play = table(FIRST, SECOND, THIRD)
    play(milestones=[REACHED[0]])
    assert (notebook().act.number, notebook().act.milestones) == (0, ["reached", "open"])
    prompt = play(milestones=[{"id": 2, "status": "failed"}])
    assert f"{SECRET} stone 1" not in prompt and f"[2] {SECRET} stone 2" in prompt
    assert (notebook().act.number, notebook().act.milestones) == (1, [])
    # A failure without a text of its own leads to nothing in particular.
    assert facts(notebook) == []
    assert f"{SECRET} Act Two" in play()


def test_a_failure_becomes_a_fact_in_full(table, notebook):
    play = table(FIRST, SECOND)
    play(milestones=[{"id": 1, "status": "failed"}])
    assert facts(notebook) == [FAILURE] and notebook().facts[0].established
    # What is settled stays so.
    prompt = play(milestones=[REACHED[0]])
    assert FAILURE in prompt
    assert notebook().act.milestones == ["failed", "open"] and facts(notebook) == [FAILURE]


def test_unknown_milestones_change_nothing(table, notebook):
    play = table(FIRST, SECOND)
    play(milestones=[{"id": 0, "status": "reached"}, {"id": 3, "status": "failed"}])
    assert notebook().act.milestones == ["open", "open"] and facts(notebook) == []


def test_at_most_one_act_ends_in_a_turn(table, notebook):
    play = table(FIRST, SECOND, THIRD)
    play(revealed=clue(notebook, 1))
    play(revealed=clue(notebook, 2), milestones=REACHED)
    # The second clue belonged to the next act, so it was not there to be found.
    assert notebook().act.number == 1
    assert [item.known for item in notebook().main.reveals] == [True, False, False]


def test_waiting_changes_nothing(table, notebook):
    play = table(FIRST, SECOND)
    play()
    before = notebook()
    for _ in range(3):
        play()
    assert notebook().act == before.act and notebook().main == before.main


# --- Discoveries -------------------------------------------------------------


def test_discoveries_of_later_acts_wait(table, notebook):
    play = table(FIRST, SECOND)
    play(revealed=clue(notebook, 1))
    prompt = play(revealed=clue(notebook, 2), main_plot_over=True)
    assert "until a later act" in prompt and f"{SECRET} clue 2" not in prompt
    assert ENDING not in prompt
    assert not notebook().main.reveals[1].known and not notebook().main.over
    play(milestones=REACHED)
    assert f"{SECRET} clue 2" in play()


def test_discoveries_left_behind_come_first(table, notebook):
    play = table(FIRST, SECOND)
    play(milestones=REACHED)
    prompt = play(revealed=clue(notebook, 1))
    assert f"{SECRET} clue 1" in prompt and f"{SECRET} clue 2" not in prompt
    assert f"{SECRET} clue 2" in play()


def test_an_act_without_milestones_ends_with_its_discoveries(table, notebook):
    play = table(SECOND, THIRD)
    play()
    assert notebook().act.number == 0
    play(revealed=clue(notebook, 1))
    assert (notebook().act.number, notebook().act.milestones) == (1, ["open"])


def test_the_last_act_leads_to_the_endings(table, notebook):
    play = table(SECOND, THIRD)
    play(revealed=clue(notebook, 1))
    play(revealed=clue(notebook, 2))
    assert ENDING in play(milestones=[REACHED[0]])
    # The acts are over, but the player still decides how it ends.
    prompt = play()
    assert notebook().act.number == 2
    assert ENDING in prompt and f"{SECRET} Act Three" not in prompt
    play(main_plot_over=True)
    assert notebook().main.over


# --- Escalation --------------------------------------------------------------


def test_an_escalation_happens_once(table, notebook):
    play = table(FIRST, SECOND)
    play(escalated=True)
    assert facts(notebook) == [EFFECT]
    prompt = play(remove_facts=[notebook().facts[0].id], escalated=True)
    assert EFFECT in prompt and f"{SECRET} trigger" not in prompt
    assert facts(notebook) == []


def test_an_escalation_ends_with_its_act(table, notebook):
    play = table(FIRST, SECOND)
    play(milestones=REACHED)
    assert f"{SECRET} trigger" not in play(escalated=True)
    assert facts(notebook) == []


# --- Undo --------------------------------------------------------------------


def test_undo_and_regenerate_turn_back_the_acts(table, notebook, call):
    play = table(FIRST, SECOND)
    play()
    before = notebook()
    play(milestones=[{"id": 1, "status": "failed"}, REACHED[1]], escalated=True)
    after = notebook()
    assert after.act.number == 1 and len(after.facts) == 2
    call("POST", "/turns/turn-0002/regenerate", {"client_turn_id": "turn-again"})
    assert notebook() == after
    assert call("GET", "/state")["undo"]["warning"] is None
    call("POST", "/turns/turn-again/undo", {}, status=204)
    assert notebook() == before


def test_out_of_character_the_acts_stand_still(table, notebook):
    play = table(FIRST, SECOND)
    play()
    before = notebook()
    prompt = play(ooc=True, milestones=REACHED, escalated=True)
    assert SECRET not in prompt and prompt_service.ACT_RULES not in prompt
    assert notebook() == before


# --- Other campaigns ---------------------------------------------------------


def test_older_campaigns_begin_where_their_discoveries_are(table, notebook, game, settings):
    play = table(FIRST, SECOND, THIRD)
    old = notebook()
    for reveal in old.main.reveals[:2]:
        reveal.known = True
    data = json.loads(old.model_dump_json())
    del data["act"]
    with open_db(campaign_db_path(settings, game.slug)) as db:
        db.execute("UPDATE dm_notebook SET data = ?", (json.dumps(data),))
    assert f"{SECRET} Act Two" in play()
    # Everything in it was known already.
    assert notebook().act.number == 2


def test_campaigns_without_acts_are_told_nothing_of_them(table, notebook):
    play = table()
    play()
    prompt = play(milestones=REACHED, escalated=True)
    assert prompt_service.NOTEBOOK_RULES in prompt
    assert prompt_service.ACT_RULES not in prompt and "The act the story is in" not in prompt
    assert ENDING in prompt and notebook().act is None


def test_import_keeps_and_checks_the_progress(table, notebook, game, settings):
    play = table(FIRST, SECOND)
    play(milestones=[REACHED[0]])
    url = f"{CAMPAIGNS}/{game.slug}/export"

    def copy():
        return game.client.post(f"{CAMPAIGNS}/import", content=game.client.get(url).content)

    with open_db(campaign_db_path(settings, copy().json()["slug"])) as other:
        assert notebook_service.read(other) == notebook()
    for act in ({"number": 9}, {"number": 0, "milestones": ["open"]}):
        data = json.loads(notebook().model_dump_json()) | {"act": act}
        with open_db(campaign_db_path(settings, game.slug)) as db:
            db.execute("UPDATE dm_notebook SET data = ?", (json.dumps(data),))
        assert copy().status_code == 422


@pytest.mark.parametrize("value", [5, "x", [{"id": 1}, {"id": 1, "status": "won"}, None]])
def test_a_bad_report_costs_the_turn_nothing(value):
    secrets = {"milestones": value, "escalated": "yes", "hook_used": True}
    parsed = parse_reply(json.dumps({"messages": [{"text": "Hi"}], "dm_notebook": secrets}))
    assert (parsed.status, parsed.notebook.milestones) == ("ok", [])
    assert parsed.notebook.escalated is False and parsed.notebook.hook_used


# --- Leaks -------------------------------------------------------------------


def test_nothing_of_the_acts_reaches_the_player(table, game, settings, monkeypatch, caplog):
    caplog.set_level("INFO")
    monkeypatch.setattr(memory_service, "SUMMARIZE_AT_TURNS", 4)
    monkeypatch.setattr(memory_service, "KEEP_RECENT_TURNS", 2)
    play = table(FIRST, SECOND)
    play(milestones=[{"id": 1, "status": "failed"}], escalated=True)
    for _ in range(5):
        prompt = play()
    assert FAILURE in prompt and EFFECT in prompt
    parts = ("", "/state", "/turns", "/journal", "/summary", "/world", "/log", "/log?format=json")
    for path in parts:
        response = game.client.get(f"{CAMPAIGNS}/{game.slug}{path}")
        assert response.status_code == 200 and SECRET not in response.text
    sent = [json.loads(request.content)["messages"] for request in game.provider.requests]
    others = [m for m in sent if not m[0]["content"].startswith("You are the Dungeon Master")]
    assert others and SECRET not in json.dumps(others)
    with open_db(campaign_db_path(settings, game.slug)) as db:
        turns = turn_service.completed_turns(db)
    image = prompt_service.build_image_prompt("Draw", turns, [], rating="general")
    assert SECRET not in json.dumps(image) + caplog.text


# --- Writing them ------------------------------------------------------------


@pytest.mark.parametrize(
    ("act", "path"),
    [
        ({"title": "Empty"}, "story.acts.1"),
        ({**SECOND, "escalation": {"trigger": "x"}}, "story.acts.1.escalation"),
        ({**SECOND, "escalation": {"effect": "x"}}, "story.acts.1.escalation"),
    ],
)
def test_acts_that_do_little_are_warned_about(client, act, path):
    review = check(client, story(FIRST, act))
    assert review["errors"] == [] and paths(review["warnings"]) == [path]
    assert review["warnings"][0]["spoiler"]


def test_milestones_and_escalation_can_be_drafted(game):
    act = {
        "title": "One",
        "milestones": [{"text": "They land", "if_failed": "They drown"}, {"if_failed": "x"}],
        "escalation": {"trigger": "A bell", "effect": "A storm"},
    }
    reply = {"draft": {"story": {"main": MAIN, "acts": [act]}}}
    game.provider.reply = game.completion(json.dumps(reply))
    body = {"blueprint": draft(), "sections": ["story"]}
    response = game.client.post(f"{API}/generate", json=body)
    assert response.status_code == 200, response.text
    (written,) = response.json()["sections"]["story"]["acts"]
    # The one without a text is nothing by itself.
    assert written["milestones"] == act["milestones"][:1]
    assert written["escalation"] == act["escalation"]


def test_what_is_drafted_later_is_shown_the_milestones(game):
    reply = {"draft": {"players": {"starting_hook": "Rain"}}}
    game.provider.reply = game.completion(json.dumps(reply))
    body = {"blueprint": story(FIRST), "sections": ["players"]}
    assert game.client.post(f"{API}/generate", json=body).status_code == 200
    for text in (f"{SECRET} stone 1", FAILURE, f"{SECRET} trigger", EFFECT):
        assert text in game.prompt()
