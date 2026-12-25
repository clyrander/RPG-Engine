from __future__ import annotations

import pytest


def test_journal_is_paged_from_the_newest(call):
    for number in range(1, 6):
        call("POST", "/journal", {"text": f"Note {number}"}, status=201)
    page = call("GET", "/journal?limit=2")
    assert [entry["text"] for entry in page["entries"]] == ["Note 5", "Note 4"]
    assert page["has_more"] is True
    page = call("GET", f"/journal?limit=3&before={page['entries'][-1]['id']}")
    assert [entry["text"] for entry in page["entries"]] == ["Note 3", "Note 2", "Note 1"]
    assert page["has_more"] is False


def test_edits_during_a_turn_are_kept(game, call):
    game.answer("Paid.", currency_delta={"gp": 1}, add_items=["Rope"])
    reply = game.provider.reply

    def handle(_request):
        call("POST", "/coins", {"gp": 2})
        call("POST", "/items", {"name": "Rope", "quantity": 4}, status=201)
        call("POST", "/journal", {"text": "Mine"}, status=201)
        return reply

    game.provider.handle = handle
    assert game.play().status_code == 200
    state = call("GET", "/state")
    assert state["coins"]["label"] == "3g"
    assert [(item["name"], item["quantity"]) for item in state["items"]] == [("Rope", 5)]
    assert [entry["text"] for entry in call("GET", "/journal")["entries"]] == ["Mine"]


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", "/coins", {"gold": 1}),
        ("POST", "/coins", {"gp": 10**30}),
        ("POST", "/items", {"name": " "}),
        ("POST", "/items", {"name": "Rope", "quantity": 0}),
        ("PATCH", "/items/1", {"name": ""}),
        ("PATCH", "/items/1", {"note": None}),
        ("PATCH", "/items/0", {"note": "x"}),
        ("POST", "/journal", {"text": "  "}),
        ("POST", "/journal", {"text": "x", "turn_id": 1}),
        ("GET", "/journal?limit=101", None),
        ("PATCH", "/summary", {"text": " "}),
        ("POST", "/quests", {"title": " "}),
        ("PATCH", "/quests/1", {"status": "maybe"}),
        ("POST", "/relationships", {"name": "Mira", "score": 11}),
        ("PATCH", "/relationships/1", {"score": -11}),
        ("PATCH", "/relationships/1", {"mood": 1}),
        ("POST", "/relationships/1/events", {"text": " "}),
        ("POST", "/relationships/1/events", {"text": "x", "kind": "huge"}),
    ],
)
def test_invalid_requests_are_rejected(call, method, path, body):
    call(method, path, body, status=422)


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "/state", None),
        ("POST", "/turns/turn-0001/undo", {}),
        ("PATCH", "/turns/turn-0001", {"messages": {"0": "Hi"}}),
        ("POST", "/turns/turn-0001/regenerate", {"client_turn_id": "turn-0002"}),
        ("POST", "/coins", {"gp": 1}),
        ("POST", "/items", {"name": "Rope"}),
        ("PATCH", "/items/99", {"quantity": 2}),
        ("DELETE", "/items/99", None),
        ("GET", "/journal", None),
        ("GET", "/summary", None),
        ("PATCH", "/summary", {"text": "Hi"}),
        ("POST", "/journal", {"text": "Hi"}),
        ("PATCH", "/journal/99", {"text": "Hi"}),
        ("DELETE", "/journal/99", None),
        (
            "POST",
            "/characters",
            {
                "name": "Mira",
                "class_name": "Rogue",
                "abilities": dict.fromkeys(("STR", "DEX", "CON", "INT", "WIS", "CHA"), 10),
            },
        ),
        ("PATCH", "/characters/99", {"xp": 1}),
        ("DELETE", "/characters/99", None),
        ("GET", "/characters/99/level-up", None),
        ("POST", "/characters/99/level-up", {"to_level": 2}),
        ("POST", "/quests", {"title": "Find the bell"}),
        ("PATCH", "/quests/99", {"note": "x"}),
        ("DELETE", "/quests/99", None),
        ("POST", "/relationships", {"name": "Mira"}),
        ("PATCH", "/relationships/99", {"score": 1}),
        ("DELETE", "/relationships/99", None),
        ("POST", "/relationships/99/events", {"text": "Lied"}),
        ("DELETE", "/relationships/1/events/99", None),
    ],
)
def test_requests_need_a_session_and_an_available_campaign(game, call, method, path, body):
    if path.endswith("/99"):
        call(method, path, body, status=404)
    unknown = game.client.request(method, f"/api/campaigns/nope{path}", json=body)
    assert unknown.status_code == 404
    game.client.app.state.unavailable_campaigns[game.slug] = "damaged"
    call(method, path, body, status=503)
    game.client.cookies.clear()
    call(method, path, body, status=401)
