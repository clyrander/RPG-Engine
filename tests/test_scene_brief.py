from __future__ import annotations

import json

import pytest

from app.db.campaign_db import campaign_db_path
from app.db.connection import open_db
from app.schemas.scene_image import MAX_BRIEF_TEXT, read_brief

ABILITIES = {"STR": 8, "DEX": 14, "CON": 13, "INT": 10, "WIS": 12, "CHA": 18}
BRIEF = {
    "shot_type": "duo",
    "setting": "stone quay in fog",
    "lighting": "lantern light",
    "present": [{"name": "Mira", "clothing": "wool cloak", "action": "waving"}],
    "absent": ["Brom"],
}


def reply(brief=BRIEF, text="Mira waves."):
    return json.dumps({"messages": [{"text": text}], "scene_brief": brief})


@pytest.fixture
def images_on(game):
    changes = {"image_provider": "openrouter", "image_model": "some/image-model"}
    assert game.client.patch("/api/settings", json=changes).status_code == 200
    game.provider.reply = game.completion(reply())


@pytest.fixture
def briefs(game, settings):
    def read():
        with open_db(campaign_db_path(settings, game.slug)) as db:
            rows = db.execute("SELECT scene_brief FROM turns ORDER BY id").fetchall()
        return [json.loads(row[0]) if row[0] else None for row in rows]

    return read


def system(game):
    return json.loads(game.provider.requests[-1].content)["messages"][0]["content"]


def test_the_brief_is_saved_with_its_turn_and_not_shown(game, images_on, briefs):
    response = game.play()
    assert response.status_code == 200
    (saved,) = briefs()
    assert saved["setting"] == "stone quay in fog"
    # One person cannot be a duo.
    assert saved["shot_type"] == "intimate"
    assert saved["present"] == BRIEF["present"]
    assert "scene_brief" not in response.text and "stone quay" not in response.text
    assert "stone quay" not in json.dumps(game.turns())
    assert "Scene brief:" in system(game)


@pytest.mark.parametrize("ooc", [False, True])
def test_no_brief_without_pictures_or_out_of_character(game, call, briefs, ooc):
    if ooc:
        changes = {"image_provider": "openrouter", "image_model": "some/image-model"}
        assert game.client.patch("/api/settings", json=changes).status_code == 200
    # Also if the model writes one anyway.
    game.provider.reply = game.completion(reply())
    call("POST", "/turns", {"client_turn_id": "turn-0001", "text": "Hi", "ooc": ooc})
    assert briefs() == [None]
    assert "Scene brief:" not in system(game)


@pytest.mark.parametrize("brief", [None, "a quay", [1], {}, {"present": "Mira"}])
def test_a_bad_brief_costs_the_turn_nothing(game, images_on, briefs, brief):
    game.provider.reply = game.completion(reply(brief))
    response = game.play()
    assert response.json()["status"] == "complete"
    assert response.json()["parse_status"] == "ok"
    assert briefs() == [None]


def test_an_unreadable_reply_does_not_show_the_brief(game, images_on, briefs):
    broken = '{"messages": [{"text": "Mist."} oops], "scene_brief": {"setting": "quay"'
    game.provider.reply = game.completion(broken)
    response = game.play()
    assert "Mist." in response.text
    assert "scene_brief" not in response.text and "quay" not in response.text
    assert briefs() == [None]


def test_editing_a_turn_drops_its_brief_only_if_the_text_changes(
    game, call, images_on, briefs
):
    game.play()
    call("PATCH", "/turns/turn-0001", {"messages": {"0": "Mira waves."}})
    assert briefs()[0] is not None
    call("PATCH", "/turns/turn-0001", {"messages": {"0": "Mira bows."}})
    assert briefs() == [None]


@pytest.mark.parametrize(
    ("rating", "rule"),
    [("general", "everyone stays clothed"), ("explicit", "an adult is nude")],
)
def test_only_adult_campaigns_assume_nudity(game, call, images_on, rating, rule):
    changes = {"content_rating": rating}
    assert game.client.patch(f"/api/campaigns/{game.slug}", json=changes).status_code == 200
    game.play()
    assert rule in " ".join(system(game).split())


def test_the_dungeon_master_gets_the_usual_clothes_and_no_other_looks(
    game, call, images_on
):
    body = {"name": "Mira", "class_name": "Bard", "abilities": ABILITIES}
    body |= {"visual_prompt": "silver hair. Usually wears: green cloak, gloves."}
    call("POST", "/characters", body, status=201)
    game.play()
    assert '"usually_wears":"green cloak, gloves"' in system(game)
    assert "silver hair" not in system(game)


@pytest.mark.parametrize(
    ("wanted", "number", "shot"),
    [
        ("intimate", 1, "intimate"),
        ("duo", 2, "duo"),
        ("intimate", 2, "intimate"),
        ("duo", 1, "intimate"),
        ("group", 2, "duo"),
        ("duo", 3, "group"),
        ("establishing", 2, "establishing"),
        ("group", 4, "establishing"),
        ("intimate", 0, "establishing"),
        ("nonsense", 1, "intimate"),
    ],
)
def test_the_shot_fits_the_number_of_people(wanted, number, shot):
    people = [{"name": f"p{index}"} for index in range(number)]
    brief = read_brief({"shot_type": wanted, "setting": "quay", "present": people})
    assert brief.shot_type == shot


def test_brief_texts_are_tidied():
    brief = read_brief({"setting": "  quay [OOC: +2 to Brom]\n fog " + "x" * 900})
    assert brief.setting.startswith("quay fog x")
    assert len(brief.setting) == MAX_BRIEF_TEXT
