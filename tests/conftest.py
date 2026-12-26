from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.schemas.notebook import Notebook
from app.services import image_service, llm_service, plot_service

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


class FakeProvider:
    """Answers with each of .replies in turn, then with .reply."""

    def __init__(self) -> None:
        self.reply = httpx.Response(200, json={"data": [{"id": "b/two"}, {"id": "a/one"}]})
        self.replies: list[httpx.Response | Exception] = []
        self.requests: list[httpx.Request] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        reply = self.replies.pop(0) if self.replies else self.reply
        if isinstance(reply, Exception):
            raise reply
        return reply


@pytest.fixture
def provider(monkeypatch):
    """Replace the network between the app and the LLM provider."""
    fake = FakeProvider()
    monkeypatch.setattr(
        llm_service,
        "_client",
        lambda timeout: httpx.Client(transport=httpx.MockTransport(fake.handle)),
    )
    return fake


@pytest.fixture
def image_server(monkeypatch):
    """Replace the network between the app and the image server."""
    fake = FakeProvider()
    monkeypatch.setattr(
        image_service,
        "_client",
        lambda timeout: httpx.Client(transport=httpx.MockTransport(fake.handle)),
    )
    return fake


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


class Game:
    """A campaign ready to play against the fake provider."""

    def __init__(self, client, provider, slug: str) -> None:
        self.client = client
        self.provider = provider
        self.slug = slug
        self.url = f"/api/campaigns/{slug}/turns"
        self.answer("Fog rolls in.")

    @staticmethod
    def completion(content: str) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    def answer(self, text: str, **changes) -> None:
        reply = {"messages": [{"speaker": "DM", "text": text}], "state_changes": changes}
        self.provider.reply = self.completion(json.dumps(reply))

    def play(self, turn_id: str = "turn-0001", text: str = "I look around"):
        return self.client.post(self.url, json={"client_turn_id": turn_id, "text": text})

    def turns(self) -> list[dict]:
        return self.client.get(self.url).json()["turns"]

    def prompt(self, index: int = -1) -> str:
        """The user part of a prompt sent to the provider."""
        return json.loads(self.provider.requests[index].content)["messages"][1]["content"]


@pytest.fixture
def planning(monkeypatch):
    """Play without a secret plan, which takes a request of its own. Tests of the plan
    override this fixture."""
    monkeypatch.setattr(plot_service, "prepare", lambda *_, **__: Notebook())


@pytest.fixture
def game(client, provider, planning):
    body = {"display_name": "Veleria", "description": "A foggy harbour"}
    slug = client.post("/api/campaigns", json=body).json()["slug"]
    settings = {"llm_model": "some/model", "openrouter_api_key": "sk-test-key-12345"}
    assert client.patch("/api/settings", json=settings).status_code == 200
    return Game(client, provider, slug)


@pytest.fixture
def call(game):
    """Send a request below the campaign's URL and check the status code."""

    def send(method: str, path: str, body=None, *, status: int = 200):
        response = game.client.request(method, f"/api/campaigns/{game.slug}{path}", json=body)
        assert response.status_code == status, response.text
        return None if status == 204 else response.json()

    return send
