"""A very rare line in the prompt of a turn."""

from __future__ import annotations

import pytest

from app.db.campaign_db import campaign_db_path
from app.db.connection import open_db
from app.schemas.game import TurnOut
from app.schemas.notebook import MainPlot, Notebook
from app.schemas.state import CampaignState
from app.services import notebook_service, prompt_service

CAMPAIGN = {"display_name": "Veleria", "description": "", "system_tag": "dnd5e", "content_rating": "general"}


@pytest.fixture
def roll(monkeypatch):
    """Decide the roll, and count how often it is made."""

    def fix(value):
        calls = []

        def randint(low, high):
            calls.append((low, high))
            return value

        monkeypatch.setattr(prompt_service.random, "randint", randint)
        return calls

    return fix


def make_state():
    plot = MainPlot(id=1, hook="h", truth="t", actors=[], reveals=[], endings=[])
    journal = [
        {"id": number, "turn_id": number, "text": "x" * 300, "created_at": ""}
        for number in range(1, 10)
    ]
    return CampaignState(items=[], npcs=[], notebook=Notebook(main=plot), journal=journal)


def build(state=None, **options):
    prompt = prompt_service.build_prompt(
        CAMPAIGN, state or make_state(), [], player_text="Hello", dice_pool=[7], **options
    )
    return "".join(message["content"] for message in prompt.messages)


@pytest.mark.parametrize(("value", "count"), [(1, 1), (2, 0), (139_838_160, 0)])
def test_only_a_one_adds_the_line(roll, value, count):
    calls = roll(value)
    assert build().count(prompt_service.FOURTH_WALL) == count
    assert calls == [(1, 139_838_160)]


def test_a_small_context_does_not_roll_again(roll):
    calls = roll(1)
    # So small that the prompt is assembled again for each part that is given up.
    assert prompt_service.FOURTH_WALL in build(context=2048)
    assert len(calls) == 1


def test_nothing_is_rolled_out_of_character(roll):
    calls = roll(1)
    assert prompt_service.FOURTH_WALL not in build(ooc=True)
    assert calls == []


def test_other_prompts_never_roll(roll):
    calls = roll(1)
    turn = TurnOut(
        id=1,
        client_turn_id="turn-0001",
        status="complete",
        kind="play",
        player_text="Hello",
        parse_status="ok",
        error=None,
        created_at="",
        messages=[],
        image=None,
        image_pending=False,
    )
    prompts = [
        prompt_service.build_image_prompt("Draw", [turn], [], rating="general")[0],
        prompt_service.build_plan_prompt(CAMPAIGN, make_state(), [], summary=None),
        prompt_service.build_summary_prompt(CAMPAIGN, None, []),
    ]
    text = "".join(message["content"] for prompt in prompts for message in prompt)
    assert calls == [] and prompt_service.FOURTH_WALL not in text


def test_the_notebook_is_left_alone(roll):
    roll(1)
    state = make_state()
    before = state.model_copy(deep=True)
    assert prompt_service.FOURTH_WALL in build(state)
    assert state == before


def test_nothing_of_it_is_stored(game, settings, roll):
    path = campaign_db_path(settings, game.slug)

    def dump():
        with open_db(path) as db:
            return "\n".join(db.iterdump()), notebook_service.read(db)

    _, before = dump()
    roll(1)
    assert game.play().status_code == 200
    title = prompt_service.FOURTH_WALL.partition("\n")[0]
    assert title in game.prompt()
    stored, after = dump()
    assert title not in stored and "unseen observer" not in stored
    assert after == before

    roll(2)
    assert game.play("turn-0002").status_code == 200
    assert title not in game.prompt()
