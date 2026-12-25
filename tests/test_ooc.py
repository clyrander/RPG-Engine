from __future__ import annotations

import httpx

ABILITIES = {"STR": 8, "DEX": 14, "CON": 13, "INT": 10, "WIS": 12, "CHA": 18}


def direct(game, text="Skip to the evening", turn_id="turn-0001"):
    body = {"client_turn_id": turn_id, "text": text, "ooc": True}
    return game.client.post(game.url, json=body)


def test_instructions_are_marked_in_the_prompt_and_the_story(game, call):
    game.answer("Evening falls.", currency_delta={"gp": 1})
    turn = direct(game).json()
    assert (turn["kind"], turn["player_text"]) == ("ooc", "Skip to the evening")
    assert "THE PLAYER SPEAKS OUT OF CHARACTER" in game.prompt()
    assert "THE PLAYER'S TURN" not in game.prompt()
    assert call("GET", "/state")["coins"]["label"] == "1g"
    game.play("turn-0002")
    assert "Player, out of character: Skip to the evening" in game.prompt()
    assert "THE PLAYER'S TURN" in game.prompt()
    log = game.client.get(f"/api/campaigns/{game.slug}/log").text
    assert "*Out of character:*\n\n> Skip to the evening" in log
    assert log.count("Out of character") == 1


def test_no_time_passes_and_nobody_dies(game, call):
    body = {"name": "Mira", "class_name": "Bard", "abilities": ABILITIES}
    mira = call("POST", "/characters", body, status=201)
    call("PATCH", f"/characters/{mira['id']}", {"hp_current": 0})
    before = call("GET", "/state")["characters"], call("GET", "/world")["map"]["time"]
    turn = direct(game).json()
    assert [message["text"] for message in turn["messages"]] == ["Fog rolls in."]
    after = call("GET", "/state")["characters"], call("GET", "/world")["map"]["time"]
    assert after == before
    game.answer("Night falls.", hours_passed=12)
    direct(game, turn_id="turn-0002")
    assert call("GET", "/world")["map"]["time"] != before[1]


def test_retry_and_regenerate_stay_out_of_character(game, call):
    game.provider.reply = httpx.Response(400)
    assert direct(game).status_code == 502
    game.answer("Fine.")
    assert game.play(text="Skip to the evening").json()["kind"] == "ooc"
    again = call("POST", "/turns/turn-0001/regenerate", {"client_turn_id": "turn-0002"})
    assert again["kind"] == "ooc"
    assert "OUT OF CHARACTER" in game.prompt()
