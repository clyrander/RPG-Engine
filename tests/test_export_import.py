from __future__ import annotations

import io
import json
import sqlite3
import stat
import zipfile
from dataclasses import replace

import pytest

from app.db import migrations
from app.db.campaign_db import campaign_db_path, campaign_dir
from app.db.connection import open_db
from app.services import export_service

API = "/api/campaigns"
PNG = b"\x89PNG\r\n\x1a\n" + b"pixels"


@pytest.fixture
def exported(client, settings):
    """Entries of a real export containing data and one image."""
    body = {"display_name": "Veleria — Hamn", "description": "Fog", "system_tag": "dnd5e"}
    slug = client.post(API, json=body).json()["slug"]
    (campaign_dir(settings, slug) / "assets" / "hero.png").write_bytes(PNG)
    with open_db(campaign_db_path(settings, slug)) as conn:
        conn.execute("INSERT INTO campaign_meta VALUES ('note', 'hej')")
    response = client.get(f"{API}/{slug}/export")
    assert response.status_code == 200, response.text
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def pack(entries) -> bytes:
    buffer = io.BytesIO()
    items = entries.items() if isinstance(entries, dict) else entries
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in items:
            archive.writestr(name, data)
    return buffer.getvalue()


def upload(client, content: bytes):
    return client.post(
        f"{API}/import", content=content, headers={"Content-Type": "application/zip"}
    )


def assert_rejected(client, settings, content, status=422):
    before = sorted(settings.campaigns_dir.iterdir())
    response = upload(client, content)
    assert response.status_code == status, response.text
    assert sorted(settings.campaigns_dir.iterdir()) == before
    assert list(settings.tmp_dir.iterdir()) == []
    assert len(client.get(API).json()) == len(before)


def edit_database(entries, tmp_path, sql):
    path = tmp_path / "edit.db"
    path.write_bytes(entries["campaign.db"])
    conn = sqlite3.connect(path)
    conn.executescript(sql)
    conn.close()
    return entries | {"campaign.db": path.read_bytes()}


def test_round_trip_creates_a_copy_with_everything(client, settings, exported):
    manifest = json.loads(exported["manifest.json"])
    assert set(exported) == {"manifest.json", "campaign.db", "assets/hero.png"}
    assert manifest["schema_version"] == len(migrations.CAMPAIGN_MIGRATIONS)

    response = upload(client, pack(exported))
    assert response.status_code == 201, response.text
    copy = response.json()
    assert copy["slug"] == "veleria_hamn_2"
    assert (copy["display_name"], copy["description"]) == ("Veleria — Hamn", "Fog")
    assert (campaign_dir(settings, copy["slug"]) / "assets/hero.png").read_bytes() == PNG
    with open_db(campaign_db_path(settings, copy["slug"])) as conn:
        assert conn.execute("SELECT value FROM campaign_meta").fetchone()[0] == "hej"
    assert list(settings.tmp_dir.iterdir()) == []


@pytest.mark.parametrize(
    "name",
    [
        "../evil.png",
        "assets/../../evil.png",
        "/etc/evil.png",
        "assets\\..\\evil.png",
        "C:/evil.png",
        "assets//evil.png",
        "assets/./evil.png",
        "assets/evil.svg",
        "assets/evil.png.html",
        "global.db",
        "campaign.db-wal",
        "assets/" + "a" * 250 + ".png",
        "assets/hero.png/nested.png",
    ],
)
def test_unsafe_or_unexpected_paths_are_rejected(client, settings, exported, name):
    assert_rejected(client, settings, pack(exported | {name: PNG}))
    assert not list(settings.data_dir.parent.rglob("evil*"))


def test_symlinks_are_rejected(client, settings, exported):
    link = zipfile.ZipInfo("assets/link.png")
    link.create_system = 3
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    content = pack([*exported.items(), (link, "/etc/passwd")])
    assert_rejected(client, settings, content)


@pytest.mark.filterwarnings("ignore:Duplicate name")
def test_duplicates_are_rejected(client, settings, exported):
    assert_rejected(client, settings, pack([*exported.items(), ("assets/hero.png", PNG)]))


@pytest.mark.parametrize("missing", ["manifest.json", "campaign.db"])
def test_required_files(client, settings, exported, missing):
    del exported[missing]
    assert_rejected(client, settings, pack(exported))


@pytest.mark.parametrize(
    "change",
    [
        {"assets/fake.png": b"<script>alert(1)</script>"},
        {"assets/empty.png": b""},
        {"campaign.db": b"not a database" * 500},
        {"campaign.db": b""},
        {"manifest.json": b"{}"},
        {"manifest.json": b"\xff\xfe"},
    ],
)
def test_bad_contents_are_rejected(client, settings, exported, change):
    assert_rejected(client, settings, pack(exported | change))


@pytest.mark.parametrize("change", [{"slug": "../x"}, {"schema_version": 99}])
def test_bad_manifest_values_are_rejected(client, settings, exported, change):
    manifest = json.loads(exported["manifest.json"]) | change
    assert_rejected(client, settings, pack(exported | {"manifest.json": json.dumps(manifest)}))


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE TRIGGER t AFTER INSERT ON campaign_meta BEGIN DELETE FROM campaign_meta; END",
        "CREATE VIEW v AS SELECT * FROM campaign_meta",
        "CREATE TABLE extra (id INTEGER)",
        "PRAGMA user_version = 0",
        "PRAGMA user_version = 99",
    ],
)
def test_unexpected_database_schema_is_rejected(client, settings, exported, tmp_path, sql):
    assert_rejected(client, settings, pack(edit_database(exported, tmp_path, sql)))


def test_not_a_zip_and_truncated_zip_are_rejected(client, settings, exported):
    assert_rejected(client, settings, b"hello")
    assert_rejected(client, settings, b"")
    assert_rejected(client, settings, pack(exported)[:-40])


def test_corrupt_entry_is_rejected(client, settings, exported):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:
        for name, data in exported.items():
            archive.writestr(name, data)
    content = buffer.getvalue().replace(b"pixels", b"pixelz")
    assert_rejected(client, settings, content)


@pytest.mark.parametrize(
    "limits",
    [{"max_import_files": 2}, {"max_uncompressed_bytes": 1000}],
)
def test_archive_limits(client, settings, exported, limits):
    client.app.state.settings = replace(settings, **limits)
    assert_rejected(client, settings, pack(exported))


def test_zip_bomb_ratio_is_rejected(client, settings, exported):
    bomb = PNG + b"\0" * (export_service.RATIO_CHECK_MIN_BYTES + 1)
    assert_rejected(client, settings, pack(exported | {"assets/bomb.png": bomb}))


def test_older_campaigns_are_migrated_on_import(client, settings, exported, monkeypatch):
    newer = migrations.CAMPAIGN_MIGRATIONS + (("CREATE TABLE added (id INTEGER)",),)
    monkeypatch.setattr("app.db.campaign_db.CAMPAIGN_MIGRATIONS", newer)
    monkeypatch.setattr("app.services.export_service.CAMPAIGN_MIGRATIONS", newer)
    response = upload(client, pack(exported))
    assert response.status_code == 201, response.text
    with open_db(campaign_db_path(settings, response.json()["slug"])) as conn:
        assert migrations.schema_version(conn) == len(newer)
        assert conn.execute("SELECT value FROM campaign_meta").fetchone()[0] == "hej"


def test_import_requires_a_session(anon, settings):
    assert upload(anon, b"x" * 100).status_code == 401
    assert list(settings.tmp_dir.iterdir()) == []
