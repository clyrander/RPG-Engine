from __future__ import annotations

import json

import httpx
import pytest


@pytest.fixture
def log_url(game):
    """A campaign with one completed and one failed turn."""
    messages = [
        {"speaker": "DM", "type": "narration", "text": "Fog rolls in."},
        {"speaker": "Örjan", "type": "character", "action": "nods", "text": "Välkommen!"},
        {"speaker": "DM", "type": "dice_check", "text": "Perception 17 vs DC 15"},
    ]
    game.provider.reply = game.completion(json.dumps({"messages": messages}))
    assert game.play(text="I knock\nand wait").status_code == 200
    game.provider.reply = httpx.Response(400)
    assert game.play("turn-0002", text="This one fails").status_code == 502
    return f"/api/campaigns/{game.slug}/log"


def test_markdown_log(client, log_url):
    response = client.get(log_url)
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/markdown; charset=utf-8"
    disposition = response.headers["content-disposition"]
    assert disposition.startswith('attachment; filename="veleria_log_')
    assert disposition.endswith('.md"')
    for expected in (
        "# Veleria\n\nA foggy harbour\n",
        "> I knock\n> and wait\n\nFog rolls in.\n",
        "**Örjan** *(nods)*: Välkommen!",
        "`Dice check` Perception 17 vs DC 15",
    ):
        assert expected in response.text
    assert "This one fails" not in response.text


def test_json_log(client, log_url):
    response = client.get(log_url, params={"format": "json"})
    assert response.headers["content-type"] == "application/json"
    assert "Välkommen!" in response.text
    log = response.json()
    assert (log["slug"], log["display_name"]) == ("veleria", "Veleria")
    (turn,) = log["turns"]
    assert turn.keys() == {"created_at", "kind", "player_text", "messages"}
    assert turn["player_text"] == "I knock\nand wait"
    assert [message["speaker"] for message in turn["messages"]] == ["DM", "Örjan", "DM"]


def test_log_of_a_new_campaign_is_empty(client, game):
    url = f"/api/campaigns/{game.slug}/log"
    assert client.get(url).text.startswith("# Veleria")
    assert client.get(url, params={"format": "json"}).json()["turns"] == []


def test_log_requests_are_checked(client, log_url):
    assert client.get(log_url, params={"format": "pdf"}).status_code == 422
    assert client.get("/api/campaigns/nope/log").status_code == 404
    client.cookies.clear()
    assert client.get(log_url).status_code == 401
