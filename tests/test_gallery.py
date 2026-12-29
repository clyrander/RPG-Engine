from __future__ import annotations

import pytest

from app.db.campaign_db import campaign_db_path, campaign_dir
from app.db.connection import open_db
from app.services import scene_image_service

PNG = b"\x89PNG\r\n\x1a\n" + b"pixels"
JPEG = b"\xff\xd8\xff" + b"pixels"
ORPHAN = "0" * 32 + ".png"
ABILITIES = {"STR": 8, "DEX": 14, "CON": 13, "INT": 10, "WIS": 12, "CHA": 18}


@pytest.fixture
def assets(game, settings):
    return campaign_dir(settings, game.slug) / "assets"


@pytest.fixture
def scene(game, settings):
    """Save a picture for a turn and return its filename."""

    def save(data=PNG, turn_id="turn-0001"):
        with open_db(settings.global_db_path) as conn:
            return scene_image_service.store(
                conn,
                settings,
                game.slug,
                client_turn_id=turn_id,
                data=data,
                prompt="a foggy harbour",
                model="m",
            ).filename

    return save


@pytest.fixture
def add_character(call):
    def add(name="Mira", appearance="red hair"):
        body = {"name": name, "class_name": "Bard", "abilities": ABILITIES}
        return call("POST", "/characters", body | {"visual_prompt": appearance}, status=201)

    return add


@pytest.fixture
def portrait(game):
    def upload(character, data=PNG):
        url = f"/api/campaigns/{game.slug}/characters/{character['id']}/avatar"
        response = game.client.put(url, content=data)
        assert response.status_code == 200, response.text
        return response.json()["avatar_path"].removeprefix("avatars/")

    return upload


@pytest.fixture
def listed(game):
    def get(show="all"):
        response = game.client.get(f"/api/images?show={show}")
        assert response.status_code == 200, response.text
        return {image["filename"]: image for image in response.json()}

    return get


@pytest.fixture
def act(game):
    def send(method, kind, filename, suffix="", *, status=204):
        url = f"/api/images/{game.slug}/{kind}/{filename}{suffix}"
        response = game.client.request(method, url)
        assert response.status_code == status, response.text

    return send


def files(folder):
    return sorted(path.name for path in folder.iterdir()) if folder.exists() else []


# --- Listing -----------------------------------------------------------------


def test_images_are_listed_with_their_details(
    game, assets, scene, add_character, portrait, listed
):
    game.play()
    picture, face = scene(), portrait(add_character(), JPEG)
    (assets / "scenes" / ORPHAN).write_bytes(PNG)
    (assets / "scenes" / "mine.png").write_bytes(PNG)
    images = listed()
    assert images.keys() == {picture, face, ORPHAN}
    assert images[picture] | {"created_at": ""} == {
        "slug": game.slug,
        "campaign_name": "Veleria",
        "type": "scene",
        "filename": picture,
        "name": "",
        "prompt": "a foggy harbour",
        "created_at": "",
        "size": len(PNG),
        "in_use": True,
        "locked": False,
        "can_restore": False,
    }
    assert (images[face]["name"], images[face]["prompt"]) == ("Mira", "red hair")
    assert (images[face]["type"], images[face]["in_use"]) == ("portrait", True)
    assert images[ORPHAN]["in_use"] is False
    assert listed("scene").keys() == {picture, ORPHAN}
    assert listed("portrait").keys() == {face}
    assert listed("unused").keys() == {ORPHAN}


def test_links_are_neither_listed_nor_served(game, assets, scene, listed, act, tmp_path):
    game.play()
    scene()
    secret = tmp_path / "secret"
    secret.write_bytes(PNG)
    (assets / "scenes" / ORPHAN).symlink_to(secret)
    assert ORPHAN not in listed()
    act("GET", "scene", ORPHAN, status=404)
    act("DELETE", "scene", ORPHAN, status=404)
    assert secret.exists()


# --- Deleting ----------------------------------------------------------------


def test_deleting_a_scene_keeps_its_turn(game, settings, assets, scene, act):
    game.play()
    picture = scene()
    act("DELETE", "scene", picture, status=409)  # in use, and not allowed to detach it
    assert files(assets / "scenes") == [picture]
    act("DELETE", "scene", picture, "?detach=true")
    assert files(assets / "scenes") == []
    (turn,) = game.turns()
    assert turn["image"] is None
    with open_db(campaign_db_path(settings, game.slug)) as db:
        assert db.execute("SELECT COUNT(*) FROM scene_images").fetchone()[0] == 0


def test_deleting_a_portrait_keeps_the_character(call, assets, add_character, portrait, act):
    face = portrait(add_character())
    act("DELETE", "portrait", face, "?detach=true")
    assert files(assets / "avatars") == []
    (hero,) = call("GET", "/state")["characters"]
    assert (hero["name"], hero["avatar_path"]) == ("Mira", None)
    act("DELETE", "portrait", face, status=404)


def test_deleting_unused_images_leaves_the_rest(game, assets, scene, add_character, portrait):
    game.play()
    picture, face = scene(), portrait(add_character())
    for folder in ("scenes", "avatars"):
        (assets / folder / ORPHAN).write_bytes(PNG)
    (assets / "scenes" / "mine.png").write_bytes(PNG)
    response = game.client.delete("/api/images/unused")
    assert response.json() == {"deleted": 2}
    assert files(assets / "scenes") == sorted([picture, "mine.png"])
    assert files(assets / "avatars") == [face]


@pytest.mark.parametrize(
    "path",
    [
        "scene/..%2F..%2F..%2F..%2Fglobal.db",
        "scene/%2E%2E",
        "scene/global.db",
        "scene/" + "0" * 32 + ".png%0A",
        "..%2F..%2Fsecret/" + ORPHAN,
    ],
)
def test_paths_outside_the_image_folders_are_refused(game, settings, path):
    for suffix in ("?detach=true", "/lock?discard=true"):
        response = game.client.delete(f"/api/images/{game.slug}/{path}{suffix}")
        assert response.status_code in (404, 405, 422), response.text
    assert settings.global_db_path.exists()


def test_images_need_a_session(game, scene):
    game.play()
    url = f"/api/images/{game.slug}/scene/{scene()}"
    game.client.cookies.clear()
    for method, path in (
        ("GET", "/api/images"),
        ("GET", url),
        ("DELETE", url),
        ("PUT", f"{url}/lock"),
        ("DELETE", "/api/images/unused"),
    ):
        assert game.client.request(method, path).status_code == 401
