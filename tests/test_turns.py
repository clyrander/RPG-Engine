from __future__ import annotations

import io
import zipfile

import httpx
import pytest

from app.db.campaign_db import campaign_db_path
from app.db.connection import open_db, transaction, utc_now
from app.services import prompt_service, state_service, turn_service


@pytest.fixture
def db(game, settings):
    with open_db(campaign_db_path(settings, game.slug)) as conn:
        yield conn


def insert_pending(db, turn_id="turn-0001"):
    """What a crash in the middle of a turn leaves behind."""
    db.execute(
        """
        INSERT INTO turns (client_turn_id, status, player_text, created_at)
        VALUES (?, 'pending', 'I look around', ?)
        """,
        (turn_id, utc_now()),
    )


def test_turn_is_saved_with_messages_and_state(game, db):
    before = state_service.read_state(db)
    game.answer("You find a purse.", currency_delta={"gp": 5}, journal_entry="Found a purse")
    response = game.play()
    assert response.status_code == 200, response.text
    turn = response.json()
    assert (turn["status"], turn["parse_status"]) == ("complete", "ok")
    assert turn["messages"] == [
        {
            "speaker": "DM",
            "type": "narration",
            "action": None,
            "text": "You find a purse.",
            "dice": [],
        }
    ]
    assert game.turns() == [turn]
    assert state_service.read_state(db).total_cp == 500
    campaign = game.client.get(f"/api/campaigns/{game.slug}").json()
    assert campaign["last_played_at"] is not None

    with transaction(db):
        state_service.roll_back(db, turn["id"])
    assert state_service.read_state(db) == before
    assert (before.total_cp, before.items, before.journal) == (0, [], [])


def test_an_unaffordable_purchase_is_told_and_can_be_undone(game, db, call):
    game.answer("A purse.", currency_delta={"gp": 2})
    game.play()
    before = state_service.read_state(db)
    game.answer("Sold!", currency_delta={"gp": -5}, add_items=["Sword"])
    turn = game.play("turn-0002").json()
    note = "The party could not afford 5g: it only had 2g"
    assert [message["text"] for message in turn["messages"]] == ["Sold!", note]
    assert state_service.read_state(db).total_cp == 0

    # The Dungeon Master sees it in the next turn.
    game.answer("Fog.")
    game.play("turn-0003")
    assert note in game.prompt()
    for turn_id in ("turn-0003", "turn-0002"):
        call("POST", f"/turns/{turn_id}/undo", {}, status=204)
    assert state_service.read_state(db) == before


def test_resending_a_turn_applies_it_only_once(game, db):
    game.answer("Paid.", currency_delta={"gp": 5})
    first, second = game.play(), game.play()
    assert (second.status_code, second.json()) == (200, first.json())
    assert len(game.provider.requests) == 1
    assert state_service.read_state(db).total_cp == 500


def test_prompt_has_the_state_history_and_dice(game, monkeypatch):
    pools = [[1] * 10, list(range(11, 21))]
    monkeypatch.setattr(turn_service, "_roll_dice", lambda: pools.pop(0))
    game.answer("A bell tolls.", currency_delta={"gp": 12, "cp": 5}, add_items=["Rope"])
    game.play(text="I listen")
    game.play("turn-0002", text="I wait")
    prompt = game.prompt()
    for expected in (
        "Player: I listen\nDM: A bell tolls.",
        "Coins: 12 gp, 0 sp, 5 cp",
        "- 1 x Rope",
        "11, 12, 13, 14, 15, 16, 17, 18, 19, 20",
        "THE PLAYER'S TURN\nI wait",
    ):
        assert expected in prompt
    assert b"A foggy harbour" in game.provider.requests[-1].content


def test_long_histories_keep_the_newest_text():
    assert prompt_service._newest(["aaaa", "bbbb", "cccc"], 10) == ["bbbb", "cccc"]
    assert prompt_service._newest(["a", "x" * 50 + "end"], 5) == ["xxend"]
    assert prompt_service._newest([], 5) == []


def test_other_requests_during_a_turn(game):
    seen = {}

    def handle(_request):
        seen["same"] = game.play()
        seen["other"] = game.play("turn-0002")
        seen["delete"] = game.client.delete(f"/api/campaigns/{game.slug}")
        seen["turns"] = game.turns()
        return game.completion("Done")

    game.provider.handle = handle
    assert game.play().status_code == 200
    for name in ("same", "other", "delete"):
        assert seen[name].status_code == 409
        assert seen[name].json()["error"]["code"] == "turn_in_progress"
    assert [turn["status"] for turn in seen["turns"]] == ["pending"]
    assert len(game.turns()) == 1
    assert game.client.delete(f"/api/campaigns/{game.slug}").status_code == 204


def test_failed_turn_keeps_the_text_and_the_dice_for_a_retry(game, db):
    game.provider.reply = httpx.Response(400)
    assert game.play().status_code == 502
    (failed,) = game.turns()
    assert (failed["status"], failed["player_text"]) == ("failed", "I look around")
    assert "Check the model" in failed["error"]
    dice = db.execute("SELECT dice_pool FROM turns").fetchone()[0]

    # Playing on and retrying later puts the retried turn last.
    game.answer("Fog.")
    game.play("turn-0002")
    retried = game.play()
    assert (retried.json()["status"], retried.json()["error"]) == ("complete", None)
    assert [turn["client_turn_id"] for turn in game.turns()] == ["turn-0002", "turn-0001"]
    query = "SELECT dice_pool FROM turns WHERE client_turn_id = 'turn-0001'"
    assert db.execute(query).fetchone()[0] == dice


def test_error_while_saving_changes_nothing(game, db, monkeypatch):
    def fail(*_):
        raise RuntimeError("boom")

    monkeypatch.setattr(state_service, "apply_changes", fail)
    with pytest.raises(RuntimeError):
        game.play()
    (turn,) = game.turns()
    assert (turn["status"], turn["messages"]) == ("failed", [])
    assert "boom" not in turn["error"]
    monkeypatch.undo()


def test_interrupted_turn_is_shown_as_failed_and_can_be_retried(game, db):
    insert_pending(db)
    (turn,) = game.turns()
    assert (turn["status"], turn["error"]) == ("failed", turn_service.INTERRUPTED)
    assert game.play().json()["status"] == "complete"
    assert len(game.turns()) == 1


def test_new_turn_closes_an_interrupted_one(game, db):
    insert_pending(db)
    game.play("turn-0002")
    statuses = [row[0] for row in db.execute("SELECT status FROM turns ORDER BY id")]
    assert statuses == ["failed", "complete"]


def test_turns_survive_export_and_import(game):
    game.play()
    exported = game.client.get(f"/api/campaigns/{game.slug}/export").content
    with zipfile.ZipFile(io.BytesIO(exported)) as archive:
        assert "campaign.db" in archive.namelist()
    copy = game.client.post("/api/campaigns/import", content=exported).json()["slug"]
    assert game.client.get(f"/api/campaigns/{copy}/turns").json()["turns"] == game.turns()
