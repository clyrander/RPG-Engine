from __future__ import annotations

import pytest

from app.services import state_service


@pytest.mark.parametrize(
    ("total_cp", "coins", "label"),
    [
        (0, (0, 0, 0, 0), "0s"),
        (7, (0, 0, 0, 7), "7c"),
        (340, (0, 3, 4, 0), "3g 4s"),
        (1234, (1, 2, 3, 4), "1p 2g 3s 4c"),
        (25_000, (25, 0, 0, 0), "25p"),
    ],
)
def test_coins_are_split_and_labelled(total_cp, coins, label):
    result = state_service.to_coins(total_cp)
    assert (result.pp, result.gp, result.sp, result.cp) == coins
    assert (result.total_cp, result.label) == (total_cp, label)


def test_state_of_a_new_campaign(call):
    state = call("GET", "/state")
    assert state["coins"]["label"] == "0s"
    assert (state["items"], state["npcs"], state["relationships"]) == ([], [], [])
    assert (state["ambience"], state["latest_journal_id"], state["undo"]) == (None, None, None)


def test_state_follows_the_turns(game, call):
    game.answer(
        "A purse!",
        currency_delta={"gp": 5},
        add_items=[{"name": "Rope", "quantity": 2, "note": "Hemp"}],
        npc_updates=[{"name": "Mira", "note": "Smith"}],
        journal_entry="Found a purse",
        ambience="tavern",
    )
    turn = game.play().json()
    state = call("GET", "/state")
    (item,), (npc,) = state["items"], state["npcs"]
    assert state["coins"]["label"] == "5g"
    assert item == {"id": item["id"], "name": "Rope", "quantity": 2, "note": "Hemp"}
    assert npc == {"id": npc["id"], "name": "Mira", "name_key": "mira", "note": "Smith"}
    assert state["ambience"] == "tavern"

    (entry,) = call("GET", "/journal")["entries"]
    assert entry["id"] == state["latest_journal_id"]
    assert (entry["turn_id"], entry["is_player_note"]) == (turn["id"], False)


def test_coins_can_be_added_and_removed(call):
    assert call("POST", "/coins", {"gp": 2, "sp": 5})["label"] == "2g 5s"
    assert call("POST", "/coins", {"sp": -7})["label"] == "1g 8s"
    assert call("POST", "/coins", {"pp": -1})["total_cp"] == 0
    assert call("GET", "/state")["coins"]["total_cp"] == 0


def test_items_can_be_edited(call):
    item = call("POST", "/items", {"name": " Ångbåt "}, status=201)
    assert (item["name"], item["quantity"], item["note"]) == ("Ångbåt", 1, "")
    path = f"/items/{item['id']}"
    call("PATCH", path, {"quantity": 3})
    call("PATCH", path, {"note": "Wet"})
    # Changing only the case of its own name is not a conflict.
    changed = call("PATCH", path, {"name": "ångbåt"})
    assert changed == {"id": item["id"], "name": "ångbåt", "quantity": 3, "note": "Wet"}
    assert call("GET", "/state")["items"] == [changed]
    call("DELETE", path, status=204)
    assert call("GET", "/state")["items"] == []


def test_two_items_cannot_share_a_name(call):
    call("POST", "/items", {"name": "Ångbåt"}, status=201)
    torch = call("POST", "/items", {"name": "Torch"}, status=201)
    call("POST", "/items", {"name": "ÅNGBÅT"}, status=409)
    call("PATCH", f"/items/{torch['id']}", {"name": "ångbåt"}, status=409)
    assert [item["name"] for item in call("GET", "/state")["items"]] == ["Ångbåt", "Torch"]


def test_notes_can_be_edited_and_are_not_news(call):
    note = call("POST", "/journal", {"text": " The baron lies "}, status=201)
    assert (note["text"], note["is_player_note"], note["turn_id"]) == ("The baron lies", True, None)
    path = f"/journal/{note['id']}"
    changed = call("PATCH", path, {"text": "The baron is honest"})
    assert changed == {**note, "text": "The baron is honest"}
    assert call("GET", "/journal")["entries"] == [changed]
    assert call("GET", "/state")["latest_journal_id"] is None
    call("DELETE", path, status=204)
    assert call("GET", "/journal")["entries"] == []


def test_entries_by_the_dungeon_master_are_read_only(game, call):
    game.answer("Fog.", journal_entry="Arrived")
    game.play()
    (entry,) = call("GET", "/journal")["entries"]
    call("PATCH", f"/journal/{entry['id']}", {"text": "Left"}, status=403)
    call("DELETE", f"/journal/{entry['id']}", status=403)
    assert call("GET", "/journal")["entries"] == [entry]


def test_notes_are_kept_out_of_the_prompt(game, call):
    game.answer("Fog.", journal_entry="Arrived in Veleria")
    game.play()
    call("POST", "/journal", {"text": "I suspect the baron"}, status=201)
    game.play("turn-0002")
    assert "- Arrived in Veleria" in game.prompt()
    assert "I suspect the baron" not in game.prompt()
