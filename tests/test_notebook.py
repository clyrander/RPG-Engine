"""The secret notebook: planning, pace, undo, and that nothing of it reaches the player."""

from __future__ import annotations

import json

import httpx
import pytest

from app.db.campaign_db import campaign_db_path
from app.db.connection import open_db
from app.errors import LlmError
from app.services import (
    context_budget,
    memory_service,
    notebook_service,
    plot_service,
    prompt_service,
    turn_service,
)
from app.services.llm_parser import parse_plan, parse_reply

SECRET = "zqxsecret"
PLAN = {
    "established": [{"about": ["Mira"], "text": f"{SECRET} Mira owes the smith"}],
    "main": {
        "truth": f"{SECRET} The keeper drowned the light",
        "hook": f"{SECRET} main hook",
        "actors": [f"{SECRET} The keeper wants silence"],
        "reveals": [f"{SECRET} first clue", f"{SECRET} second clue"],
        "endings": [f"{SECRET} The light returns"],
    },
    "side_plots": [
        {"title": f"{SECRET} plot {n}", "hook": f"{SECRET} hook {n}", "truth": f"{SECRET} why {n}"}
        for n in (1, 2, 3)
    ],
    "threats": [
        {
            "title": f"{SECRET} The cult",
            "goal": f"{SECRET} Wake it",
            "about": ["Cult"],
            "pace": "fast",
            "steps": [f"{SECRET} sign {n}" for n in (1, 2, 3)],
        }
    ],
}


@pytest.fixture
def planning():
    """Use the real planning here."""


@pytest.fixture
def db(game, settings):
    with open_db(campaign_db_path(settings, game.slug)) as conn:
        yield conn


@pytest.fixture
def table(game):
    """Answer each kind of request, and play turns with updates to the notebook."""
    game.plans, game.prompts, game.others = [], [], []
    game.plan = json.dumps(PLAN)
    game.turn = None

    def handle(request):
        system, user = (m["content"] for m in json.loads(request.content)["messages"])
        if "preparing in secret" in system:
            game.plans.append(user)
            reply = game.plan
        elif system.startswith("You are the Dungeon Master"):
            game.prompts.append(system + user)
            reply = game.turn
        else:
            game.others.append(system + user)
            reply = "They met Mira."
        return reply if isinstance(reply, httpx.Response) else game.completion(reply)

    game.provider.handle = handle
    numbers = iter(range(1, 1000))

    def play(changes=None, *, ooc=False, text="I wait", raw=None, status=200, **update):
        reply = {
            "messages": [{"text": "Fog."}],
            "state_changes": changes or {},
            "dm_notebook": update,
        }
        game.turn = raw or json.dumps(reply)
        body = {"client_turn_id": f"turn-{next(numbers):04}", "text": text, "ooc": ooc}
        response = game.client.post(game.url, json=body)
        assert response.status_code == status, response.text
        return response.json()

    return play


# --- Planning ----------------------------------------------------------------


def test_the_plan_is_made_once_and_only_a_part_is_shown(game, table, db):
    table()
    table()
    assert len(game.plans) == 1
    prompt = game.prompts[-1]
    assert "YOUR SECRET NOTEBOOK" in prompt and "first clue" in prompt
    for hidden in ("second clue", "The light returns", "why 1", "sign 1", "hook", "main hook"):
        assert f"{SECRET} {hidden}" not in prompt
    assert len(notebook_service.read(db).side_plots) == 3


def test_an_old_campaign_is_planned_from_its_story(game, table, call, db, monkeypatch):
    monkeypatch.setattr(memory_service, "SUMMARIZE_AT_TURNS", 4)
    monkeypatch.setattr(memory_service, "KEEP_RECENT_TURNS", 2)
    game.plan = httpx.Response(400)
    changes = {
        "npc_updates": [{"name": "Mira", "note": "The innkeeper"}],
        "quest_updates": [{"title": "Find the bell"}],
        "journal_entry": "The bell is gone",
    }
    table(changes, text="Old deed")
    for _ in range(3):
        table()
    table(text="New deed")
    call("POST", "/journal", {"text": "My private note"}, status=201)
    db.execute("DELETE FROM dm_notebook")
    game.plans.clear()
    game.plan = json.dumps(PLAN)
    table(text="I greet Mira")

    (request,) = game.plans
    for expected in (
        "SUMMARY OF THE EARLIER STORY\nThey met Mira.",
        "Player: New deed",
        "Mira (The innkeeper)",
        "Find the bell, active",
        "The bell is gone",
    ):
        assert expected in request
    assert "My private note" not in request and "Old deed" not in request
    assert f"{SECRET} Mira owes the smith" in game.prompts[-1]
    assert notebook_service.read(db).facts[0].established


def test_facts_are_only_shown_in_their_scene(game, table):
    table()
    assert "owes the smith" not in game.prompts[-1]
    table(text="I ask for Mira")
    assert "owes the smith" in game.prompts[-1]


def test_a_failed_plan_costs_nothing_and_is_tried_later(game, table, db):
    game.plan = "I would rather not"
    for _ in range(plot_service.RETRY_TURNS):
        table()
    assert len(game.plans) == 1
    assert "SECRET NOTEBOOK" not in game.prompts[-1]
    # By now there is a story, which a plan must build on.
    game.plan = json.dumps(PLAN | {"established": []})
    table()
    assert len(game.plans) == 2
    assert notebook_service.read(db).main is None
    game.plan = json.dumps(PLAN)
    for _ in range(plot_service.RETRY_TURNS):
        table()
    assert notebook_service.read(db).main is not None


def test_the_plan_waits_for_a_story_with_gaps(game, table, db, monkeypatch):
    monkeypatch.setattr(turn_service, "HISTORY_TURNS", 1)
    game.plan = "no"
    table()
    db.execute("DELETE FROM dm_notebook")
    table()
    assert len(game.plans) == 1


def test_a_plan_that_is_cut_off_is_not_kept(game, table, db):
    choice = {"message": {"content": json.dumps(PLAN)}, "finish_reason": "length"}
    game.plan = httpx.Response(200, json={"choices": [choice]})
    assert table()["note"] is None
    assert len(game.plans) == 1 and notebook_service.read(db).main is None


def test_plans_are_read_leniently():
    plan = json.loads(json.dumps(PLAN))
    plan["side_plots"].append("nonsense")
    plan["threats"][0]["pace"] = "glacial"
    plan["main"]["truth"] = "x" * 5000
    parsed = parse_plan(f"Sure!\n```json\n{json.dumps(plan)}\n```")
    assert (len(parsed.side_plots), parsed.threats[0].pace) == (3, "normal")
    assert len(parsed.main.truth) == 1200
    with pytest.raises(LlmError) as caught:
        parse_plan(json.dumps({"main": {"truth": SECRET}}))
    assert SECRET not in caught.value.message


# --- Pace --------------------------------------------------------------------


def next_day(db):
    db.execute("UPDATE world SET minutes = minutes + 1440")


def test_the_main_plot_stands_still_when_ignored(table, db):
    table()
    before = notebook_service.read(db).main
    for _ in range(12):
        next_day(db)
        table()
    assert notebook_service.read(db).main == before


def test_leads_are_rare_and_never_come_in_a_fight(game, table):
    for _ in range(3):
        table()
        assert "A lead you may" not in game.prompts[-1]
    table({"in_combat": True})
    assert f"{SECRET} hook 1" in game.prompts[-1]
    table({"in_combat": False})
    assert "A lead you may" not in game.prompts[-1]
    table(hook_used=True)
    assert f"{SECRET} hook 1" in game.prompts[-1]
    for _ in range(notebook_service.HOOK_PAUSE - 1):
        table()
        assert "A lead you may" not in game.prompts[-1]
    table()
    assert f"{SECRET} main hook" in game.prompts[-1]


def test_only_the_next_discovery_counts(table, db):
    def known():
        return [reveal.known for reveal in notebook_service.read(db).main.reveals]

    table()
    first, second = (reveal.id for reveal in notebook_service.read(db).main.reveals)
    table(revealed=[second], main_plot_over=True)
    assert known() == [False, False]
    table(revealed=[first, second])
    assert known() == [True, False]
    table(revealed=[second], main_plot_over=True)
    assert notebook_service.read(db).main.over


# --- Threats -----------------------------------------------------------------


def threat(db):
    item = notebook_service.read(db).threats[0]
    return item.done, item.status


def test_a_threat_follows_the_days_but_not_in_fights_or_out_of_character(game, table, db):
    table()
    table()
    assert threat(db) == (0, "active")
    next_day(db)
    table({"in_combat": True})
    table(ooc=True)
    assert "SECRET NOTEBOOK" not in game.prompts[-1] and SECRET not in game.prompts[-1]
    table({"in_combat": False})
    assert threat(db) == (0, "active")
    table()
    assert threat(db) == (1, "active")
    table()
    assert f"latest sign may be noticed now: {SECRET} sign 1" in game.prompts[-1]
    for _ in range(2):
        next_day(db)
        table()
    assert threat(db) == (3, "finished")


def test_without_a_map_a_threat_counts_turns(table, call, db):
    call("PATCH", "/world", {"enabled": False})
    for _ in range(notebook_service.PACES["turn"]["fast"]):
        table()
    assert threat(db) == (0, "active")
    table()
    assert threat(db) == (1, "active")


def test_the_player_can_hinder_a_threat(table, db):
    table()
    next_day(db)
    table()
    next_day(db)
    table(threat={"change": "setback", "reason": "Burned", "next": "They rebuild"})
    item = notebook_service.read(db).threats[0]
    assert (item.done, item.steps[0]) == (0, "They rebuild")
    table(threat={"change": "stopped", "reason": "All caught"})
    assert threat(db) == (0, "stopped")
    assert "All caught" in notebook_service.read(db).facts[-1].text


# --- Undo --------------------------------------------------------------------


def test_undo_and_regenerate_turn_back_the_notebook_but_keep_the_plan(game, table, call, db):
    table()
    next_day(db)
    before = notebook_service.read(db)
    turn = table(facts=[{"text": f"{SECRET} new"}], revealed=[before.main.reveals[0].id])
    after = notebook_service.read(db)
    assert after != before and after.threats[0].done == 1
    assert call("GET", "/state")["undo"]["warning"] is None
    path = f"/turns/{turn['client_turn_id']}"
    call("POST", f"{path}/regenerate", {"client_turn_id": "turn-again"})
    assert notebook_service.read(db) == after
    call("POST", "/turns/turn-again/undo", {}, status=204)
    assert notebook_service.read(db) == before
    # The day passed outside a turn, which counts as an edit by the player.
    call("POST", "/turns/turn-0001/undo", {"discard_edits": True}, status=204)
    assert notebook_service.read(db).main == before.main
    table()
    assert len(game.plans) == 1


def test_snapshots_from_before_the_notebook_leave_it_alone(table, call, db):
    turn = table()
    for column in ("state_before", "state_after"):
        state = json.loads(db.execute(f"SELECT {column} FROM turns").fetchone()[0])
        del state["notebook"]
        db.execute(f"UPDATE turns SET {column} = ?", (json.dumps(state),))
    before = notebook_service.read(db)
    call("POST", f"/turns/{turn['client_turn_id']}/undo", {}, status=204)
    assert notebook_service.read(db) == before


# --- Leaks -------------------------------------------------------------------


def test_nothing_secret_reaches_the_player(game, table, call, db, monkeypatch, caplog):
    caplog.set_level("INFO")
    monkeypatch.setattr(memory_service, "SUMMARIZE_AT_TURNS", 4)
    monkeypatch.setattr(memory_service, "KEEP_RECENT_TURNS", 2)
    # A local server that is asked for JSON.
    local = {"llm_provider": "custom", "custom_base_url": "http://gpu:11434/v1"}
    settings = game.client.patch("/api/settings", json=local | {"custom_json_mode": True})
    assert settings.status_code == 200
    asked_for_json, answer = [], game.provider.handle

    def handle(request):
        asked_for_json.append("response_format" in json.loads(request.content))
        return answer(request)

    game.provider.handle = handle
    # The notebook names the keeper, but the story does not.
    call("POST", "/world/landmarks", {"name": "Keeper Rock", "q": 90, "r": 0}, status=201)
    for name in ("Keeper Lamp", "Rope"):
        call("POST", "/items", {"name": name}, status=201)
    people = {"npc_updates": [{"name": "Keeper Olof"}, {"name": "Ada"}]}
    answers = [settings.text]
    for _ in range(6):
        next_day(db)
        answers.append(table(people, facts=[{"text": f"{SECRET} fact"}], hook_used=True))
    # Names in the notebook recall nothing and move nothing.
    prompt = game.prompts[-1]
    assert f"{SECRET} The keeper" in prompt and "Keeper Rock" not in prompt
    assert prompt.index("Keeper Lamp") < prompt.index("x Rope")
    assert prompt.index("Keeper Olof") < prompt.index("- Ada")
    answers.append(table(text="I ask about the keeper"))
    prompt = game.prompts[-1]
    assert "- Keeper Rock, other\n" in prompt
    assert prompt.index("Keeper Lamp") > prompt.index("x Rope")
    assert prompt.index("Keeper Olof") > prompt.index("- Ada")
    # Turns are asked for JSON, but summaries are not.
    assert set(asked_for_json) == {True, False}
    broken = '{"messages": [{"text": "Mist."} oops], "dm_notebook": {"x": "' + SECRET + '"}}'
    answers.append(table(raw=broken))
    answers.append(table(raw='```json\n{"dm_notebook": {"x": "' + SECRET + '"}}', status=502))
    assert "Mist." in json.dumps(answers)
    for path in ("", "/state", "/turns", "/journal", "/summary", "/world", "/log", "/log?format=json"):
        response = game.client.get(f"/api/campaigns/{game.slug}{path}")
        assert response.status_code == 200
        answers.append(response.text)
    assert SECRET not in json.dumps(answers)
    assert game.others and SECRET not in "".join(game.others)
    story = turn_service.completed_turns(db)
    image = prompt_service.build_image_prompt("Draw", story, [], rating="general")
    assert SECRET not in json.dumps(image)
    # The test would prove nothing if the secrets were not there.
    assert SECRET in game.prompts[-1]

    # The new log line has the total for the whole prompt and nothing else.
    caplog.clear()
    table()
    (line,) = [m for m in caplog.messages if m.startswith("Prompt for")]
    total = -(-len(game.prompts[-1].encode()) // context_budget.BYTES_PER_TOKEN)
    assert line == (
        f"Prompt for {game.slug}: about {total} tokens, and unknown by the provider's count"
    )

    # A reply that is cut off in the middle of the notebook.
    text = '{"messages": [{"text": "Mist."}], "dm_notebook": {"x": "' + SECRET
    choice = {"message": {"content": text}, "finish_reason": "length"}
    late = [table(raw=httpx.Response(200, json={"choices": [choice]}))]
    assert late[0]["note"] == turn_service.CUT_OFF

    # A context too small for the notebook, which is then left alone too.
    settings = game.client.patch("/api/settings", json={"context_tokens": 2048})
    before = notebook_service.read(db)
    next_day(db)
    late.append(table(facts=[{"text": f"{SECRET} unseen"}]))
    prompt = game.prompts[-1]
    assert SECRET not in prompt and prompt_service.NOTEBOOK_RULES not in prompt
    assert notebook_service.read(db) == before
    assert "too small" in late[1]["note"]
    for path in ("/state", "/turns", "/summary", "/log", "/log?format=json"):
        late.append(game.client.get(f"/api/campaigns/{game.slug}{path}").text)
    shown = json.dumps(late) + settings.text + caplog.text
    assert SECRET not in shown and "notebook" not in shown.lower()


@pytest.mark.parametrize("secrets", [None, [], "x", {"threat": 5, "facts": "x", "revealed": [-1]}])
def test_a_bad_notebook_costs_the_turn_nothing(secrets):
    reply = {
        "messages": [{"text": "Hi"}],
        "state_changes": {"currency_delta": {"gp": 1}},
        "dm_notebook": secrets,
    }
    parsed = parse_reply(json.dumps(reply))
    assert (parsed.status, parsed.changes.currency_delta.total_cp) == ("ok", 100)
    assert (parsed.notebook.threat, parsed.notebook.facts) == (None, [])


def test_import_keeps_and_checks_the_notebook(game, table, db, settings):
    table()
    url = f"/api/campaigns/{game.slug}/export"
    copy = game.client.post("/api/campaigns/import", content=game.client.get(url).content)
    with open_db(campaign_db_path(settings, copy.json()["slug"])) as other:
        assert notebook_service.read(other) == notebook_service.read(db)
    db.execute("""UPDATE dm_notebook SET data = '{"facts": 5}'""")
    bad = game.client.post("/api/campaigns/import", content=game.client.get(url).content)
    assert bad.status_code == 422
