from __future__ import annotations

import pytest


def test_plain_text_reply_is_shown_as_narration(game):
    game.provider.reply = game.completion("The fog rolls in.")
    turn = game.play().json()
    assert (turn["status"], turn["parse_status"]) == ("complete", "raw_text")
    assert turn["messages"][0]["text"] == "The fog rolls in."


def test_history_is_paged_from_the_newest(game):
    for number in range(1, 6):
        game.play(f"turn-000{number}")
    page = game.client.get(game.url, params={"limit": 2}).json()
    assert [turn["client_turn_id"] for turn in page["turns"]] == ["turn-0004", "turn-0005"]
    assert page["has_more"] is True
    before = page["turns"][0]["id"]
    page = game.client.get(game.url, params={"limit": 3, "before": before}).json()
    assert len(page["turns"]) == 3
    assert page["has_more"] is False


@pytest.mark.parametrize("change", [{"llm_model": ""}, {"openrouter_api_key": None}])
def test_missing_settings_are_reported_without_saving_a_turn(game, change):
    game.client.patch("/api/settings", json=change)
    response = game.play()
    assert response.status_code == 409
    assert "Settings" in response.json()["error"]["message"]
    assert game.turns() == []
    assert game.provider.requests == []


@pytest.mark.parametrize(
    "body",
    [
        {"client_turn_id": "short", "text": "Hi"},
        {"client_turn_id": "turn/0001", "text": "Hi"},
        {"client_turn_id": "turn-0001", "text": "  "},
        {"client_turn_id": "turn-0001", "text": "x" * 8001},
        {"text": "Hi"},
    ],
)
def test_invalid_turns_are_rejected(game, body):
    assert game.client.post(game.url, json=body).status_code == 422
    assert game.turns() == []


def test_turns_need_a_session_and_an_available_campaign(game):
    assert game.client.get("/api/campaigns/nope/turns").status_code == 404
    game.client.app.state.unavailable_campaigns[game.slug] = "damaged"
    assert game.client.get(game.url).status_code == 503
    assert game.play().status_code == 503
    game.client.cookies.clear()
    assert game.client.get(game.url).status_code == 401
    assert game.play().status_code == 401
