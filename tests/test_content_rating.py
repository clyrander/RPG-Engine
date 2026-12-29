from __future__ import annotations

import io
import json
import sqlite3
import zipfile
from typing import get_args

import pytest

from app.db import global_db
from app.db.connection import open_db
from app.db.migrations import GLOBAL_MIGRATIONS, migrate
from app.schemas.common import MATURE_RATINGS, ContentRating
from app.services import prompt_service

API = "/api/campaigns"
PNG = b"\x89PNG\r\n\x1a\n" + b"pixels"
LIMITS = ("under 18", "Sexual violence is never depicted")
RATINGS = get_args(ContentRating)


def system_prompt(game, index=-1) -> str:
    return json.loads(game.provider.requests[index].content)["messages"][0]["content"]


def ratings_in(prompt) -> list[str]:
    return [rating for rating in RATINGS if f"Content rating: {rating}" in prompt]


def test_the_rating_is_an_explicit_choice(client):
    created = client.post(API, json={"display_name": "Veleria"}).json()
    assert (created["content_rating"], created["mature"]) == ("general", False)
    url = f"{API}/{created['slug']}"
    for rating in RATINGS:
        changed = client.patch(url, json={"content_rating": rating}).json()
        assert (changed["content_rating"], changed["mature"]) == (rating, rating in MATURE_RATINGS)
    # Another edit leaves it alone.
    assert client.patch(url, json={"description": "Fog"}).json()["content_rating"] == "explicit"
    for bad in ({"content_rating": None}, {"content_rating": "extreme"}, {"mature": True}):
        assert client.patch(url, json=bad).status_code == 422
    dark = client.post(API, json={"display_name": "Dark", "content_rating": "nsfw"}).json()
    assert dark["content_rating"] == "nsfw"
    assert {item["slug"]: item["content_rating"] for item in client.get(API).json()} == {
        "veleria": "explicit",
        "dark": "nsfw",
    }


def test_every_rating_has_rules_of_its_own():
    for rules in (prompt_service.CONTENT_RULES, prompt_service.IMAGE_CONTENT_RULES):
        assert set(rules) == set(RATINGS) and len(set(rules.values())) == len(RATINGS)
    assert set(prompt_service.UNWANTED_IMAGE_TERMS) == set(RATINGS)


def test_the_dungeon_master_gets_the_rating(game, call):
    for number, rating in enumerate(RATINGS):
        call("PATCH", "", {"content_rating": rating})
        game.play(f"turn-000{number}")
        prompt = system_prompt(game)
        assert ratings_in(prompt) == [rating]
        assert all(limit in prompt for limit in LIMITS)


@pytest.mark.parametrize("rating", RATINGS)
def test_the_prompt_translator_gets_the_rating(game, call, rating):
    call("PATCH", "", {"content_rating": rating})
    game.play()
    changes = {"image_provider": "openrouter", "image_model": "some/image-model"}
    changes |= {"prompt_translator_instructions": "Tags only"}
    assert game.client.patch("/api/settings", json=changes).status_code == 200
    game.provider.replies = [game.completion(json.dumps({"scene_brief": {"setting": "harbour"}}))]
    game.provider.reply = game.completion("foggy harbour")
    call("POST", "/turns/turn-0001/image-draft")
    prompt = system_prompt(game)
    assert prompt.startswith("Tags only") and ratings_in(prompt) == [rating]
    assert all(limit in prompt for limit in LIMITS)


@pytest.mark.parametrize(
    ("rating", "expected"),
    [
        ("general", "blurry, nsfw, nudity, sexual content, gore"),
        ("sensitive", "blurry, nsfw, nudity, sexual content, gore"),
        ("nsfw", "blurry, sexual acts"),
        ("explicit", "blurry"),
    ],
)
def test_the_negative_prompt_follows_the_rating(game, call, monkeypatch, rating, expected):
    seen = []

    def generate(_server, options, _prompt, lora=None):
        seen.append(options.negative_prompt)
        return PNG

    monkeypatch.setattr("app.services.image_service.generate_image", generate)
    call("PATCH", "", {"content_rating": rating})
    game.play()
    changes = {"image_provider": "comfyui", "comfyui_base_url": "http://localhost:8188"}
    changes |= {"image_model": "sdxl", "image_negative_prompt": "blurry"}
    assert game.client.patch("/api/settings", json=changes).status_code == 200
    game.provider.replies = [game.completion(json.dumps({"scene_brief": {"setting": "harbour"}}))]
    game.provider.reply = game.completion("foggy harbour")
    draft = call("POST", "/turns/turn-0001/image-draft")
    assert draft["negative_prompt"] == "blurry"
    body = {"client_turn_ids": ["turn-0001"]}
    call("POST", "/image-drafts/queue", body, status=202)
    assert seen == [expected]


@pytest.mark.parametrize("rating", RATINGS)
def test_an_import_never_turns_on_mature_content(game, call, rating):
    call("PATCH", "", {"content_rating": rating})
    exported = game.client.get(f"{API}/{game.slug}/export").content
    copy = game.client.post(f"{API}/import", content=exported).json()
    is_mature = rating in MATURE_RATINGS
    kept = "general" if is_mature else rating
    assert (copy["content_rating"], copy["mature_turned_off"]) == (kept, is_mature)
    assert game.client.get(f"{API}/{copy['slug']}").json()["content_rating"] == kept


@pytest.mark.parametrize("mature", [False, True])
def test_older_archives_only_say_mature_or_not(game, mature):
    exported = game.client.get(f"{API}/{game.slug}/export").content
    older = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(exported)) as source, zipfile.ZipFile(older, "w") as target:
        for name in source.namelist():
            data = source.read(name)
            if name == "manifest.json":
                manifest = json.loads(data)
                assert manifest["mature"] is False
                del manifest["content_rating"]
                data = json.dumps(manifest | {"mature": mature})
            target.writestr(name, data)
    copy = game.client.post(f"{API}/import", content=older.getvalue()).json()
    assert (copy["content_rating"], copy["mature_turned_off"]) == ("general", mature)


def test_existing_campaigns_keep_what_they_allowed(tmp_path):
    path = tmp_path / "global.db"
    migrate(path, GLOBAL_MIGRATIONS[:1], create=True)
    add = "INSERT INTO campaigns (slug, display_name, created_at) VALUES (?, 'Old', '')"
    with open_db(path) as conn:
        conn.execute(add, ("old",))
    migrate(path, GLOBAL_MIGRATIONS[:2])
    with open_db(path) as conn:
        conn.execute(add, ("dark",))
        conn.execute("UPDATE campaigns SET mature = 1 WHERE slug = 'dark'")
    migrate(path, GLOBAL_MIGRATIONS)
    with open_db(path) as conn:
        old = global_db.get_campaign(conn, "old")
        assert old["content_rating"] == "general" and "mature" not in old
        assert global_db.get_campaign(conn, "dark")["content_rating"] == "explicit"
        # The registry.json of campaigns deleted before the upgrade.
        del old["content_rating"]
        for slug, extra, expected in (
            ("oldest", {}, "general"),
            ("tame", {"mature": 0}, "general"),
            ("wild", {"mature": 1}, "explicit"),
        ):
            global_db.insert_campaign(conn, old | extra | {"slug": slug})
            assert global_db.get_campaign(conn, slug)["content_rating"] == expected
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE campaigns SET content_rating = 'extreme'")


@pytest.mark.parametrize(
    ("path", "script"), [("/", "campaigns.js"), ("/campaigns/new", "newcampaign.js")]
)
def test_campaign_forms_have_the_choice(client, path, script):
    page = client.get(path).text
    assert 'name="content_rating"' in page
    assert all(f'<option value="{rating}">' in page for rating in RATINGS)
    assert "content_rating" in client.get(f"/static/js/{script}").text
