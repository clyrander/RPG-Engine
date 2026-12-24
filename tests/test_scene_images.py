from __future__ import annotations

import io
import sqlite3
import zipfile

import httpx
import pytest
from fastapi.testclient import TestClient

from app.db.campaign_db import campaign_db_path, campaign_dir, migrate_campaign
from app.db.connection import open_db
from app.db.migrations import CAMPAIGN_MIGRATIONS, migrate, schema_version
from app.errors import NotFound
from app.main import create_app
from app.services import scene_image_service, turn_service
from app.services.image_files import image_extension, image_matches

PNG = b"\x89PNG\r\n\x1a\n" + b"pixels"
JPEG = b"\xff\xd8\xff" + b"pixels"
WEBP = b"RIFF\0\0\0\0WEBP" + b"pixels"
ORPHAN = "0" * 32 + ".png"


@pytest.fixture
def db(game, settings):
    with open_db(campaign_db_path(settings, game.slug)) as conn:
        yield conn


@pytest.fixture
def scenes(game, settings):
    return campaign_dir(settings, game.slug) / "assets" / "scenes"


@pytest.fixture
def store(game, settings):
    """Save a picture for a turn, as the image endpoint will."""

    def save(turn_id="turn-0001", data=PNG, **options):
        values = {"prompt": "a foggy harbour", "model": "some/image-model", **options}
        with open_db(settings.global_db_path) as conn:
            return scene_image_service.store(
                conn, settings, game.slug, client_turn_id=turn_id, data=data, **values
            )

    return save


def rows(db):
    return [row["filename"] for row in db.execute("SELECT filename FROM scene_images")]


def files(folder):
    return sorted(path.name for path in folder.iterdir()) if folder.exists() else []


# --- Storing -----------------------------------------------------------------


def test_image_is_stored_as_a_private_file(game, db, scenes, store):
    turn = game.play().json()
    image = store()
    assert dict(db.execute("SELECT * FROM scene_images").fetchone()) == image.model_dump()
    assert (image.turn_id, image.prompt) == (turn["id"], "a foggy harbour")
    path = scenes / image.filename
    assert path.read_bytes() == PNG
    assert path.stat().st_mode & 0o777 == 0o600
    assert scenes.stat().st_mode & 0o777 == 0o700


def test_new_image_replaces_the_old_one(game, db, scenes, store):
    game.play()
    old, new = store(), store(data=WEBP)
    assert old.filename != new.filename
    assert rows(db) == files(scenes) == [new.filename]


@pytest.mark.parametrize(
    ("turn_id", "options", "error"),
    [
        ("turn-0009", {}, NotFound),
        ("turn-0002", {}, NotFound),  # a failed turn
        ("turn-0001", {"data": b"<svg></svg>"}, ValueError),
        ("turn-0001", {"prompt": "x" * 10_001}, ValueError),
    ],
)
def test_failing_to_store_keeps_the_old_image(game, db, scenes, store, turn_id, options, error):
    game.play()
    image = store()
    game.provider.reply = httpx.Response(400)
    game.play("turn-0002")
    with pytest.raises(error):
        store(turn_id, **options)
    assert rows(db) == files(scenes) == [image.filename]


def test_failed_write_leaves_no_file(game, db, scenes, store):
    game.play()
    image = store()
    db.execute(
        "CREATE TRIGGER stop BEFORE UPDATE ON scene_images "
        "BEGIN SELECT RAISE(ABORT, 'stopped'); END"
    )
    with pytest.raises(sqlite3.IntegrityError, match="stopped"):
        store(data=JPEG)
    assert rows(db) == files(scenes) == [image.filename]


@pytest.mark.parametrize(
    ("data", "extension"),
    [(PNG, ".png"), (JPEG, ".jpg"), (WEBP, ".webp"), (b"GIF89a", None), (b"", None)],
)
def test_images_are_recognised_by_content(data, extension):
    assert image_extension(data) == extension
    assert image_matches(".jpeg", data) is (extension == ".jpg")


# --- Undo and Regenerate -----------------------------------------------------


def test_undo_removes_only_that_turns_image(game, call, db, scenes, store):
    game.play()
    game.play("turn-0002")
    kept, _ = store(), store("turn-0002")
    call("POST", "/turns/turn-0002/undo", {}, status=204)
    assert rows(db) == files(scenes) == [kept.filename]


@pytest.mark.parametrize(
    ("action", "body"), [("undo", {}), ("regenerate", {"client_turn_id": "turn-0002"})]
)
def test_refused_request_keeps_the_image(game, call, db, scenes, store, action, body):
    game.answer("Paid.", currency_delta={"gp": 5})
    game.play()
    image = store()
    call("POST", "/coins", {"gp": 1})
    call("POST", f"/turns/turn-0001/{action}", body, status=409)
    assert rows(db) == files(scenes) == [image.filename]


def test_rolled_back_undo_keeps_the_image(game, settings, db, scenes, store):
    game.play()
    image = store()
    db.execute(
        "CREATE TRIGGER stop AFTER DELETE ON turns "
        "BEGIN SELECT RAISE(ABORT, 'stopped'); END"
    )
    with (
        open_db(settings.global_db_path) as conn,
        pytest.raises(sqlite3.IntegrityError, match="stopped"),
    ):
        turn_service.undo_turn(
            conn, settings, game.slug, client_turn_id="turn-0001", discard_edits=False
        )
    assert rows(db) == files(scenes) == [image.filename]


@pytest.mark.parametrize("answered", [True, False])
def test_regenerate_removes_the_image(game, call, db, scenes, store, answered):
    game.play()
    store()
    if not answered:
        game.provider.reply = httpx.Response(400)
    body = {"client_turn_id": "turn-0002"}
    call("POST", "/turns/turn-0001/regenerate", body, status=200 if answered else 502)
    assert rows(db) == files(scenes) == []


def test_late_image_is_not_given_to_another_turn(game, call, db, scenes, store):
    first = game.play().json()
    call("POST", "/turns/turn-0001/undo", {}, status=204)
    assert game.play("turn-0002").json()["id"] == first["id"]
    with pytest.raises(NotFound):
        store("turn-0001")
    assert rows(db) == files(scenes) == []


def test_undo_works_if_the_file_cannot_be_deleted(game, call, db, scenes, store):
    game.play()
    path = scenes / store().filename
    path.unlink()
    path.mkdir()
    call("POST", "/turns/turn-0001/undo", {}, status=204)
    assert (game.turns(), rows(db)) == ([], [])


# --- Startup and migration ---------------------------------------------------


def test_startup_removes_only_files_without_a_row(game, settings, scenes, store):
    game.play()
    image = store()
    avatar = scenes.parent / ORPHAN
    for path in (scenes / ORPHAN, scenes / "mine.png", avatar):
        path.write_bytes(PNG)
    with TestClient(create_app(settings)):
        pass
    assert files(scenes) == sorted([image.filename, "mine.png"])
    assert avatar.exists()


def test_v4_campaign_is_upgraded_with_its_turns(tmp_path):
    path = tmp_path / "campaign.db"
    migrate(path, CAMPAIGN_MIGRATIONS[:4], create=True)
    with open_db(path) as conn:
        conn.execute(
            """
            INSERT INTO turns (client_turn_id, status, player_text, created_at)
            VALUES ('turn-0001', 'complete', 'hi', '')
            """
        )
    migrate_campaign(path)
    with open_db(path) as conn:
        assert schema_version(conn) == len(CAMPAIGN_MIGRATIONS)
        assert conn.execute("SELECT player_text FROM turns").fetchone()[0] == "hi"
        assert rows(conn) == []


# --- Export and import -------------------------------------------------------


@pytest.fixture
def copy(game, settings):
    """Export the campaign and import it again, returning the new folder or the error."""

    def send(*, without=None, status=201):
        exported = game.client.get(f"/api/campaigns/{game.slug}/export").content
        buffer = io.BytesIO()
        with (
            zipfile.ZipFile(io.BytesIO(exported)) as old,
            zipfile.ZipFile(buffer, "w") as new,
        ):
            for name in old.namelist():
                if name != without:
                    new.writestr(name, old.read(name))
        response = game.client.post("/api/campaigns/import", content=buffer.getvalue())
        assert response.status_code == status, response.text
        body = response.json()
        return campaign_dir(settings, body["slug"]) if status == 201 else body["error"]

    return send


def test_images_survive_export_and_import(game, scenes, store, copy):
    game.play()
    image = store()
    (scenes / ORPHAN).write_bytes(PNG)
    folder = copy()
    assert files(folder / "assets" / "scenes") == [image.filename]
    assert (folder / "assets" / "scenes" / image.filename).read_bytes() == PNG
    with open_db(folder / "campaign.db") as conn:
        assert rows(conn) == [image.filename]


def test_row_without_a_file_is_dropped_on_import(game, store, copy):
    game.play()
    image = store()
    folder = copy(without=f"assets/scenes/{image.filename}")
    with open_db(folder / "campaign.db") as conn:
        assert rows(conn) == []
        assert conn.execute("SELECT COUNT(*) FROM turns").fetchone()[0] == 1


@pytest.mark.parametrize(
    "change",
    [
        "filename = '../../../../global.db'",
        "filename = '/etc/passwd'",
        "filename = 'hero.png'",
        f"filename = '{'0' * 32}.svg'",
        f"filename = '{ORPHAN}' || char(10)",
        "prompt = hex(zeroblob(6000))",
    ],
)
def test_invalid_rows_are_not_imported(game, settings, db, store, copy, change):
    game.play()
    store()
    db.execute(f"UPDATE scene_images SET {change}")
    assert "invalid scene image" in copy(status=422)["message"]
    assert len(game.client.get("/api/campaigns").json()) == 1
    assert list(settings.tmp_dir.iterdir()) == []
