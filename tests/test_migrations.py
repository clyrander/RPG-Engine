from __future__ import annotations

from hashlib import sha256

import pytest

from app.config import load_settings
from app.db.campaign_db import (
    campaign_db_path,
    campaign_dir,
    create_campaign_files,
    migrate_all,
)
from app.db.connection import open_db, snapshot
from app.db.global_db import init_global_db
from app.db.migrations import (
    CAMPAIGN_MIGRATIONS,
    GLOBAL_MIGRATIONS,
    migrate,
    schema_version,
)
from app.errors import MigrationError

V1 = (("CREATE TABLE a (id INTEGER)",),)
V2 = V1 + (("ALTER TABLE a ADD COLUMN name TEXT",),)
BROKEN_V2 = V1 + (("CREATE TABLE b (id INTEGER)", "THIS IS NOT SQL"),)


# SHA-256 of each shipped migration. Changing one breaks existing databases and exports,
# so never edit a line here. A new migration adds its own line.
SHIPPED = {
    "global": [
        "d64eb7b5f3b6b70f281721b59bc8b7178cc4238c77004e20c43edcbd6bf579d5",
        "ad1eaaabdff9fb6b2dc316e95166b5a253090f0b56f2f34d71fc0a11ac8a0514",
        "7c018ad675af49f9f953506103268e7ff2ed904f416b2e72e3c4672e2f88a865",
    ],
    "campaign": [
        "e2566d5e7a2062a2325b1bcf7b9972421c111dacad3ff77f897092b1532b20d8",
        "c6970eada86b8a5157740e435628276c48ae02627b246c3736f29a6f6e88fdf8",
        "ea250d879d779dd858c3e702952d2376ab034d60b907e2b2d162594b6e006405",
        "14cfe538735dba16137ed84767f0eb81556f67016d8b12e6644d0b6ee2ce279e",
        "454730855c4e9d5bf43e1879af1435fdc51ea393c39b78328b0d02181905cdaa",
        "80e338d5d251b3f37bc216f132f8a678bf9774b81791671f97854e1d0238a8d8",
        "26001881604f01aa7b51e0d8a1b98b0480f696dff9fa4d7cf54f4b813491aa56",
        "911e462fe438766ca15259845436da52f6274e535268e99f7ad5485b853b9d39",
        "7573ecc7d22e45e13ba5fb414ffdba7237e067ce18229a990dffa1e4f1a09c75",
        "5a7c9c1d276a45c540c2ba75de988f94ae78f2f7a366f1e3cb04128027ec30ad",
        "e4d1476db80f82cec97b16dd894fa06e575af9f388aa92d6c402d733b150a49d",
        "045ec2d290393e19499b5a27d306a4cd64dca1fad30d15edbf5b99370bdfffc1",
        "5450208f46bd2e40848900df2b6cbeea6744ca93ebb923d4218ee7ba6567204f",
        "ce71b02eb17b413fd7bb0d548394648a3348593c9ea876f2701fc8a1e5385b76",
        "81d03ea2c1e04bd7792e972d5248d6ce754461b1939806fa27caa7730c5ee1ab",
        "cdd50644e4f6413a34067e598561f133b603ea96e2f08a6d0fe77ccfef179542",
        "85ea3414ebe613d7837057d8eb1b4681fdb7e26c21c43674b51546b06e44edd0",
        "02f75e9bb9d736571892e3beae0f9bd84ef0e5b799a93ad3dae22fe10888b1e0",
        "68bcaf1d4a6c481d19bd49287b1fb812949e40620df19e40155bf6de09be046a",
        "3bbded3e05cc5043de0c748d2c1f2760858daf41c71547d576175529283a79f7",
        "40160d089f81ef49b6489f89aed4c6ef7990e7b902caf1c080b564f326d6c4b3",
    ],
}


@pytest.mark.parametrize(
    ("name", "migrations"), [("global", GLOBAL_MIGRATIONS), ("campaign", CAMPAIGN_MIGRATIONS)]
)
def test_shipped_migrations_are_never_edited(name, migrations):
    assert [sha256(repr(item).encode()).hexdigest() for item in migrations] == SHIPPED[name]


def table_names(conn):
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def test_global_db_is_created_private_and_reinitialises(settings):
    init_global_db(settings)
    init_global_db(settings)
    assert settings.global_db_path.stat().st_mode & 0o777 == 0o600
    with open_db(settings.global_db_path) as conn:
        assert schema_version(conn) == len(GLOBAL_MIGRATIONS)
        assert {"campaigns", "admin", "sessions", "settings"} <= table_names(conn)
    assert list(settings.backups_dir.iterdir()) == []


def test_upgrade_keeps_data_and_makes_a_backup(tmp_path):
    path, backups = tmp_path / "x.db", tmp_path / "backups"
    backups.mkdir()
    migrate(path, V1, create=True)
    with open_db(path) as conn:
        conn.execute("INSERT INTO a VALUES (7)")

    assert migrate(path, V2, backup_dir=backups) == 2

    with open_db(path) as conn:
        assert tuple(conn.execute("SELECT id, name FROM a").fetchone()) == (7, None)
    (backup,) = backups.iterdir()
    with open_db(backup) as conn:
        assert schema_version(conn) == 1
        assert conn.execute("SELECT id FROM a").fetchone()[0] == 7


def test_failed_migration_rolls_back_completely(tmp_path):
    path = tmp_path / "x.db"
    migrate(path, V1, create=True)
    with pytest.raises(MigrationError):
        migrate(path, BROKEN_V2)
    with open_db(path) as conn:
        assert schema_version(conn) == 1
        assert table_names(conn) == {"a"}


def test_newer_database_is_refused_untouched(tmp_path):
    path = tmp_path / "x.db"
    migrate(path, V2, create=True)
    with pytest.raises(MigrationError, match="newer"):
        migrate(path, V1)
    with open_db(path) as conn:
        assert schema_version(conn) == 2


def test_missing_database_is_not_silently_created(tmp_path):
    path = tmp_path / "missing.db"
    with pytest.raises(MigrationError):
        migrate(path, V1)
    assert not path.exists()


def test_one_bad_campaign_does_not_block_others(settings):
    for slug in ("good", "bad"):
        create_campaign_files(campaign_dir(settings, slug))
    campaign_db_path(settings, "bad").write_bytes(b"not a database" * 100)

    failures = migrate_all(settings, ["bad", "missing", "good"])

    assert failures.keys() == {"bad", "missing"}
    with open_db(campaign_db_path(settings, "good")) as conn:
        assert schema_version(conn) == len(CAMPAIGN_MIGRATIONS)


def test_snapshot_includes_uncheckpointed_writes(settings, tmp_path):
    create_campaign_files(campaign_dir(settings, "live"))
    source, target = campaign_db_path(settings, "live"), tmp_path / "copy.db"
    with open_db(source) as conn:
        conn.execute("INSERT INTO campaign_meta VALUES ('k', 'v')")
        snapshot(source, target)
    with open_db(target) as conn:
        assert conn.execute("SELECT value FROM campaign_meta").fetchone()[0] == "v"
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "delete"


@pytest.mark.parametrize("slug", ["", "..", "../x", "a/b", "_a", "A", "a\n", "a" * 64])
def test_invalid_slugs_never_become_paths(settings, slug):
    with pytest.raises(ValueError):
        campaign_dir(settings, slug)


def test_settings_defaults_are_secure_and_env_is_parsed(tmp_path):
    assert load_settings({}).cookie_secure is True
    parsed = load_settings(
        {
            "RPG_DATA_DIR": str(tmp_path),
            "RPG_PUBLIC_ORIGIN": "https://RPG.example.com/",
            "RPG_TRUSTED_PROXIES": "172.18.0.0/16, 10.0.0.1",
            "RPG_MAX_UPLOAD_MB": "2",
            "RPG_LOG_LEVEL": "debug",
        }
    )
    assert (load_settings({}).log_level, parsed.log_level) == ("INFO", "DEBUG")
    assert parsed.public_origin == "https://rpg.example.com"
    assert len(parsed.trusted_proxies) == 2
    assert parsed.max_upload_bytes == 2 * 1024 * 1024


@pytest.mark.parametrize(
    "env",
    [
        {"RPG_COOKIE_SECURE": "maybe"},
        {"RPG_PUBLIC_ORIGIN": "rpg.example.com"},
        {"RPG_MAX_UPLOAD_MB": "-1"},
        {"RPG_LOG_LEVEL": "loud"},
    ],
)
def test_bad_settings_fail_loudly(env):
    with pytest.raises(ValueError):
        load_settings(env)
