from __future__ import annotations

import ipaddress
from dataclasses import replace

import pytest
from starlette.requests import Request

from app.dependencies import get_client_ip


@pytest.mark.parametrize("origin", ["https://evil.example", "null", ""])
def test_foreign_origins_are_rejected(client, origin):
    response = client.post("/api/auth/logout", headers={"Origin": origin})
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "bad_origin"


def test_oversized_bodies_are_rejected_with_and_without_a_length(anon):
    chunk = b"x" * 65536
    assert anon.post("/api/auth/login", content=chunk * 17).status_code == 413
    response = anon.post(
        "/api/auth/login",
        content=(chunk for _ in range(17)),
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 413


def test_health_and_security_headers(anon):
    response = anon.get("/healthz")
    assert response.json() == {"status": "ok"}
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    ("peer", "forwarded", "expected"),
    [
        ("203.0.113.9", "1.1.1.1", "203.0.113.9"),
        ("10.0.0.1", "1.1.1.1, 198.51.100.7", "198.51.100.7"),
        ("10.0.0.1", "198.51.100.7, 10.0.0.2", "198.51.100.7"),
        ("10.0.0.1", "garbage", "10.0.0.1"),
        ("10.0.0.1", None, "10.0.0.1"),
    ],
)
def test_forwarded_for_is_only_believed_from_trusted_proxies(
    settings, peer, forwarded, expected
):
    trusted = replace(settings, trusted_proxies=(ipaddress.ip_network("10.0.0.0/24"),))
    headers = [(b"x-forwarded-for", forwarded.encode())] if forwarded else []
    request = Request({"type": "http", "client": (peer, 1), "headers": headers})
    assert get_client_ip(request, trusted) == expected
