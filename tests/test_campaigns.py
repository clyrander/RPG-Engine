from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import global_db
from app.db.campaign_db import campaign_db_path, campaign_dir
from app.main import create_app
from app.services.campaign_service import slugify

API = "/api/campaigns"


def create(client, name="Veleria", **extra):
    response = client.post(API, json={"display_name": name, **extra})
    assert response.status_code == 201, response.text
    return response.json()


def file_state(root: Path):
    return {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize(
    ("name", "slug"),
    [
        ("Veleria — Hamnkonspirationen", "veleria_hamnkonspirationen"),
        ("Åäö Ærø", "aao_aero"),
        ("../../etc", "etc"),
        ("龍", "campaign"),
        ("x" * 200, "x" * 63),
    ],
)
def test_slugify(name, slug):
    assert slugify(name) == slug


def test_create_makes_files_and_unique_slugs(client, settings):
    first, second = create(client), create(client)
    assert (first["slug"], second["slug"]) == ("veleria", "veleria_2")
    assert first["available"] is True
    assert campaign_db_path(settings, "veleria").is_file()
    assert (campaign_dir(settings, "veleria") / "assets").is_dir()
    assert list(settings.tmp_dir.iterdir()) == []


def test_long_names_still_get_unique_valid_slugs(client):
    slugs = {create(client, "x" * 100)["slug"] for _ in range(3)}
    assert len(slugs) == 3 and max(map(len, slugs)) == 63


def test_failed_create_leaves_nothing_behind(client, settings, monkeypatch):
    def fail(*_):
        raise RuntimeError("boom")

    monkeypatch.setattr(global_db, "insert_campaign", fail)
    with pytest.raises(RuntimeError):
        client.post(API, json={"display_name": "Veleria"})
    assert client.get(API).json() == []
    assert list(settings.campaigns_dir.iterdir()) == []
    assert list(settings.tmp_dir.iterdir()) == []


def test_rename_changes_only_the_registry(client, settings):
    slug = create(client, description="Old harbour")["slug"]
    before = file_state(settings.campaigns_dir)
    response = client.patch(f"{API}/{slug}", json={"display_name": "  Nytt namn  "})
    assert response.status_code == 200
    assert response.json()["display_name"] == "Nytt namn"
    assert response.json()["slug"] == slug
    assert response.json()["description"] == "Old harbour"
    assert file_state(settings.campaigns_dir) == before


@pytest.mark.parametrize(
    "body", [{"slug": "new"}, {"display_name": "  "}, {"display_name": None}, {"system_tag": ""}]
)
def test_invalid_updates_are_rejected(client, body):
    slug = create(client)["slug"]
    assert client.patch(f"{API}/{slug}", json=body).status_code == 422


def test_unknown_campaign_is_404(client):
    assert client.get(f"{API}/nope").status_code == 404
    assert client.patch(f"{API}/nope", json={"display_name": "x"}).status_code == 404
    assert client.delete(f"{API}/nope").status_code == 404
    assert client.get(f"{API}/nope/export").status_code == 404


def test_delete_moves_to_trash_and_frees_the_slug(client, settings):
    slug = create(client)["slug"]
    assert client.delete(f"{API}/{slug}").status_code == 204
    assert client.get(API).json() == []
    (trashed,) = settings.trash_dir.iterdir()
    assert (trashed / "campaign.db").is_file()
    assert json.loads((trashed / "registry.json").read_text())["display_name"] == "Veleria"
    assert create(client)["slug"] == slug


def test_damaged_campaign_is_reported_and_can_be_deleted(client, settings):
    create(client, "Good")
    create(client, "Bad")
    campaign_db_path(settings, "bad").write_bytes(b"garbage" * 1000)
    with TestClient(
        create_app(settings),
        headers={"Origin": settings.public_origin},
        cookies=dict(client.cookies),
    ) as restarted:
        listed = {c["slug"]: c["available"] for c in restarted.get(API).json()}
        assert listed == {"good": True, "bad": False}
        assert restarted.get(f"{API}/bad/export").status_code == 503
        assert restarted.delete(f"{API}/bad").status_code == 204
