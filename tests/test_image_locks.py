from __future__ import annotations

import io
import zipfile

import pytest
from fastapi.testclient import TestClient

from app.db.campaign_db import campaign_db_path, campaign_dir, migrate_campaign
from app.db.connection import open_db
from app.db.migrations import CAMPAIGN_MIGRATIONS, migrate, schema_version
from app.main import create_app
from tests.test_gallery import (  # noqa: F401 - fixtures
    JPEG,
    PNG,
    act,
    add_character,
    assets,
    files,
    listed,
    portrait,
    scene,
)


def test_a_locked_scene_survives_replacement_restart_and_cleanup(
    game, settings, assets, scene, listed, act
):
    game.play()
    old = scene()
    act("PUT", "scene", old, "/lock")
    new = scene(JPEG)
    with TestClient(create_app(settings)):
        pass
    assert game.client.delete("/api/images/unused").json() == {"deleted": 0}
    assert files(assets / "scenes") == sorted([old, new])
    image = listed("unused")[old]
    assert (image["locked"], image["can_restore"], image["prompt"]) == (
        True,
        True,
        "a foggy harbour",
    )


def test_restoring_deletes_the_unlocked_image_it_replaces(game, assets, scene, listed, act):
    game.play()
    old = scene()
    act("PUT", "scene", old, "/lock")
    scene(JPEG)
    act("POST", "scene", old, "/restore")
    assert files(assets / "scenes") == [old]
    assert game.turns()[0]["image"]["filename"] == old
    assert listed()[old]["locked"] is True


def test_two_locked_portraits_can_be_switched(
    call, assets, add_character, portrait, listed, act
):
    mira = add_character()
    old = portrait(mira)
    act("PUT", "portrait", old, "/lock")
    new = portrait(mira, JPEG)
    act("PUT", "portrait", new, "/lock")
    for wanted in (old, new, old):
        act("POST", "portrait", wanted, "/restore")
        (hero,) = call("GET", "/state")["characters"]
        assert hero["avatar_path"] == f"avatars/{wanted}"
    assert files(assets / "avatars") == sorted([old, new])
    assert listed()[new]["in_use"] is False


def test_only_unlocking_allows_deleting(game, assets, scene, act):
    game.play()
    old = scene()
    act("PUT", "scene", old, "/lock")
    act("DELETE", "scene", old, "?detach=true", status=409)
    act("DELETE", "scene", old, "/lock")  # in use, so the file stays
    assert files(assets / "scenes") == [old]
    act("PUT", "scene", old, "/lock")
    new = scene(JPEG)
    act("DELETE", "scene", old, "/lock", status=409)
    act("DELETE", "scene", old, "/lock?discard=true")
    assert files(assets / "scenes") == [new]


def test_an_unused_image_that_is_not_locked_cannot_be_locked_or_restored(
    game, assets, scene, act
):
    game.play()
    scene()
    orphan = "0" * 32 + ".png"
    (assets / "scenes" / orphan).write_bytes(PNG)
    act("PUT", "scene", orphan, "/lock", status=409)
    act("POST", "scene", orphan, "/restore", status=409)


@pytest.mark.parametrize(
    ("action", "body", "status"),
    [("undo", {}, 204), ("regenerate", {"client_turn_id": "turn-0002"}, 200)],
)
def test_a_locked_scene_outlives_its_turn(
    game, call, assets, scene, listed, act, action, body, status
):
    game.play()
    old = scene()
    act("PUT", "scene", old, "/lock")
    call("POST", f"/turns/turn-0001/{action}", body, status=status)
    assert files(assets / "scenes") == [old]
    assert listed()[old]["can_restore"] is False
    act("POST", "scene", old, "/restore", status=409)


def test_a_locked_portrait_is_not_given_to_someone_else(
    call, assets, add_character, portrait, listed, act
):
    mira = add_character()
    face = portrait(mira)
    act("PUT", "portrait", face, "/lock")
    call("DELETE", f"/characters/{mira['id']}", status=204)
    assert files(assets / "avatars") == [face]
    assert listed()[face]["name"] == "Mira"
    assert add_character("Bram", "bald")["id"] == mira["id"]  # SQLite reuses it
    assert listed()[face]["can_restore"] is False
    act("POST", "portrait", face, "/restore", status=409)


def _import(game, *, without=None, status=201):
    exported = game.client.get(f"/api/campaigns/{game.slug}/export").content
    buffer = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(exported)) as old, zipfile.ZipFile(buffer, "w") as new:
        for name in old.namelist():
            if name != without:
                new.writestr(name, old.read(name))
    response = game.client.post("/api/campaigns/import", content=buffer.getvalue())
    assert response.status_code == status, response.text
    return response.json()


def test_locks_survive_export_and_import(game, settings, scene, act):
    game.play()
    old = scene()
    act("PUT", "scene", old, "/lock")
    new = scene(JPEG)
    folder = campaign_dir(settings, _import(game)["slug"])
    assert files(folder / "assets" / "scenes") == sorted([old, new])
    with open_db(folder / "campaign.db") as db:
        assert db.execute("SELECT filename FROM locked_images").fetchone()[0] == old
    copy = _import(game, without=f"assets/scenes/{old}")["slug"]
    with open_db(campaign_db_path(settings, copy)) as db:
        assert db.execute("SELECT COUNT(*) FROM locked_images").fetchone()[0] == 0


def test_invalid_locks_are_not_imported(game, settings, scene, act):
    game.play()
    old = scene()
    act("PUT", "scene", old, "/lock")
    with open_db(campaign_db_path(settings, game.slug)) as db:
        db.execute("UPDATE locked_images SET filename = '../../../global.db'")
    _import(game, status=422)


def test_v18_campaign_gets_the_lock_table(tmp_path):
    path = tmp_path / "campaign.db"
    migrate(path, CAMPAIGN_MIGRATIONS[:18], create=True)
    migrate_campaign(path)
    with open_db(path) as conn:
        assert schema_version(conn) == len(CAMPAIGN_MIGRATIONS) == 19
        assert conn.execute("SELECT COUNT(*) FROM locked_images").fetchone()[0] == 0
