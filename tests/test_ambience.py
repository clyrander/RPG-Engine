from __future__ import annotations

import pytest

from app.routers import ambience
from app.services.state_service import AMBIENCE_TRACKS


@pytest.fixture
def folder(monkeypatch, tmp_path):
    monkeypatch.setattr(ambience, "AUDIO_DIR", tmp_path)
    return tmp_path


def test_only_sounds_that_exist_are_offered(client, folder):
    assert client.get("/api/ambience").json() == {}
    for name in ("tavern.mp3", "tavern.ogg", "combat.mp3", "disco.mp3", "dungeon.wav"):
        (folder / name).write_bytes(b"sound")
    assert client.get("/api/ambience").json() == {
        "combat": "/static/audio/combat.mp3",
        "tavern": "/static/audio/tavern.ogg",
    }
    client.cookies.clear()
    assert client.get("/api/ambience").status_code == 401


def test_every_ambience_is_explained():
    text = (ambience.AUDIO_DIR / "README.md").read_text(encoding="utf-8")
    assert all(f"`{track}`" in text for track in AMBIENCE_TRACKS)
