from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

USERNAME = "calle"
PASSWORD = "correct horse battery"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    """Settings pointing at a throwaway data directory."""
    value = Settings(
        data_dir=tmp_path / "data",
        public_origin="http://testserver",
        cookie_secure=False,
    )
    value.ensure_directories()
    return value


@pytest.fixture
def anon(settings):
    """A client for a fresh install: no admin account yet."""
    with TestClient(
        create_app(settings), headers={"Origin": settings.public_origin}
    ) as client:
        yield client


@pytest.fixture
def client(anon):
    """A signed-in client."""
    response = anon.post(
        "/api/auth/setup",
        json={
            "token": anon.app.state.setup_token,
            "username": USERNAME,
            "password": PASSWORD,
        },
    )
    assert response.status_code == 204, response.text
    response = anon.post(
        "/api/auth/login", json={"username": USERNAME, "password": PASSWORD}
    )
    assert response.status_code == 204, response.text
    return anon
