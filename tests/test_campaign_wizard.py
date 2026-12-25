"""What the New Campaign wizard asks of the server: previews, and creating it all at once."""

from __future__ import annotations

from typing import get_args

import pytest

from app.schemas.campaigns import MAX_PARTY
from app.schemas.world import StartTerrain
from app.services import world_generator as generator
from app.services.world_generator import MAX_SEED

API = "/api/campaigns"
PREVIEW = "/api/world-preview"
ABILITIES = {"STR": 8, "DEX": 14, "CON": 13, "INT": 10, "WIS": 12, "CHA": 15}
HERO = {"name": "Örjan", "class_name": "Bard", "level": 3, "abilities": ABILITIES}
FRIEND = {"name": "Mira", "role": "companion", "class_name": "Cleric", "abilities": ABILITIES}


def preview(client, **params):
    response = client.get(PREVIEW, params=params)
    assert response.status_code == 200, response.text
    return response.json()


def seed_without(terrain):
    return next(seed for seed in range(1000) if generator.find_start(seed, terrain) is None)


@pytest.mark.parametrize("terrain", [None, *get_args(StartTerrain)])
def test_the_preview_is_the_world_that_is_made(client, terrain):
    params = {"terrain": terrain} if terrain else {}
    shown = preview(client, **params)
    assert preview(client, **params, seed=shown["seed"]) == shown
    if terrain:
        assert shown["terrain"] == terrain

    body = {"display_name": "Veleria", "start_terrain": terrain, "seed": shown["seed"]}
    slug = client.post(API, json=body).json()["slug"]
    made = client.get(f"{API}/{slug}/world").json()["map"]
    assert (made["seed"], made["position"]) == (shown["seed"], shown["position"])
    land = {(item["q"], item["r"]): item["terrain"] for item in shown["hexes"]}
    assert len(land) == 91
    assert all(land[item["q"], item["r"]] == item["terrain"] for item in made["hexes"])


def test_the_page_has_the_same_limits_and_abilities(client):
    assert f"MAX_PARTY = {MAX_PARTY};" in client.get("/static/js/partyform.js").text
    html = client.get("/campaigns/new").text
    assert all(f'data-ability="{ability}"' in html for ability in ABILITIES)


def test_the_preview_reveals_no_secrets_and_rerolls(client):
    shown = preview(client)
    assert shown.keys() == {"seed", "position", "terrain", "hexes"}
    assert all(item.keys() == {"q", "r", "terrain"} for item in shown["hexes"])
    assert len({preview(client)["seed"] for _ in range(3)}) == 3


def test_a_seed_without_the_wanted_terrain_is_explained(client, settings):
    seed = seed_without("tundra")
    response = client.get(PREVIEW, params={"terrain": "tundra", "seed": seed})
    assert response.status_code == 409
    assert "no tundra" in response.json()["error"]["message"]
    body = {"display_name": "Veleria", "start_terrain": "tundra", "seed": seed}
    assert client.post(API, json=body).status_code == 409
    assert client.get(API).json() == []
    assert list(settings.tmp_dir.iterdir()) == []


@pytest.mark.parametrize("params", [{"seed": -1}, {"seed": MAX_SEED + 1}, {"terrain": "water"}])
def test_invalid_previews_are_rejected(client, params):
    assert client.get(PREVIEW, params=params).status_code == 422


@pytest.mark.parametrize("world", [True, False])
def test_the_party_is_created_with_the_campaign(client, world):
    body = {"display_name": "Veleria", "world": world, "characters": [HERO, FRIEND]}
    slug = client.post(API, json=body).json()["slug"]
    party = client.get(f"{API}/{slug}/state").json()["characters"]
    assert [(item["name"], item["role"]) for item in party] == [
        ("Örjan", "pc"),
        ("Mira", "companion"),
    ]
    # The rules fill in the rest, as for any new character.
    assert (party[0]["xp"], party[0]["save_proficiencies"]) == (900, ["DEX", "CHA"])
    assert client.get(f"{API}/{slug}/world").json()["enabled"] is world


@pytest.mark.parametrize(
    ("characters", "status"),
    [
        ([HERO, HERO | {"name": "ÖRJAN"}], 409),
        ([HERO, FRIEND | {"class_name": "Jester"}], 422),
        ([HERO, FRIEND | {"expertise": ["Arcana"]}], 422),
        ([HERO | {"role": "npc"}], 422),
        ([HERO | {"name": f"Hero {number}"} for number in range(MAX_PARTY + 1)], 422),
    ],
)
def test_an_invalid_party_creates_nothing(client, settings, characters, status):
    body = {"display_name": "Veleria", "characters": characters}
    assert client.post(API, json=body).status_code == status
    assert client.get(API).json() == []
    assert list(settings.campaigns_dir.iterdir()) == []
    assert list(settings.tmp_dir.iterdir()) == []
