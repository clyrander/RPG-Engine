from __future__ import annotations

import time
from dataclasses import replace

import pyotp
from fastapi.testclient import TestClient

from app.db.connection import open_db
from app.dependencies import SESSION_COOKIE
from app.main import create_app
from app.services import auth_service
from tests.conftest import PASSWORD, USERNAME

PUBLIC_API = {"/api/auth/status", "/api/auth/setup", "/api/auth/login"}


def login(client, password=PASSWORD, **extra):
    return client.post(
        "/api/auth/login", json={"username": USERNAME, "password": password, **extra}
    )


def enable_totp(client):
    secret = client.post("/api/auth/totp/setup", json={"password": PASSWORD}).json()["secret"]
    code = pyotp.TOTP(secret).now()
    response = client.post("/api/auth/totp/confirm", json={"code": code})
    assert response.status_code == 200, response.text
    return secret, code, response.json()["recovery_codes"]


def test_setup_needs_the_token_and_works_once(anon):
    token = anon.app.state.setup_token
    body = {"token": "wrong", "username": USERNAME, "password": PASSWORD}
    assert anon.get("/api/auth/status").json()["setup_required"] is True
    assert anon.post("/api/auth/setup", json=body).status_code == 403
    assert anon.post("/api/auth/setup", json=body | {"token": token}).status_code == 204
    assert anon.post("/api/auth/setup", json=body | {"token": token}).status_code == 409


def test_validation_errors_do_not_echo_passwords(anon):
    body = {"token": "x", "username": USERNAME, "password": "tooshort"}
    response = anon.post("/api/auth/setup", json=body)
    assert response.status_code == 422
    assert "tooshort" not in response.text


def test_every_api_route_except_the_public_ones_needs_a_session(anon):
    checked = 0
    for path, operations in anon.app.openapi()["paths"].items():
        if path in PUBLIC_API or not path.startswith("/api/"):
            continue
        for method in operations:
            response = anon.request(method.upper(), path.replace("{slug}", "x"))
            assert response.status_code == 401, (method, path, response.text)
            checked += 1
    assert checked >= 4


def test_cookie_flags_and_logout(client, settings):
    header = login(client).headers["set-cookie"].lower()
    assert "httponly" in header and "samesite=strict" in header
    assert "secure" not in header
    token = client.cookies[SESSION_COOKIE]
    with open_db(settings.global_db_path) as conn:
        stored = [row[0] for row in conn.execute("SELECT token_hash FROM sessions")]
    assert token not in stored

    assert client.post("/api/auth/logout").status_code == 204
    client.cookies.set(SESSION_COOKIE, token)
    assert client.get("/api/auth/status").json()["authenticated"] is False


def test_cookie_is_secure_when_configured(client, settings):
    app = create_app(replace(settings, cookie_secure=True))
    with TestClient(app, headers={"Origin": settings.public_origin}) as secure:
        assert "secure" in login(secure).headers["set-cookie"].lower()


def test_expired_session_is_rejected(client, settings):
    with open_db(settings.global_db_path) as conn:
        conn.execute("UPDATE sessions SET expires_at = '2000-01-01T00:00:00.000000Z'")
    assert client.post("/api/auth/logout").status_code == 401


def test_login_is_throttled_even_for_the_right_password(client):
    for _ in range(auth_service.MAX_ATTEMPTS):
        assert login(client, "wrong").status_code == 401
    response = login(client)
    assert response.status_code == 429
    assert int(response.headers["retry-after"]) > 0


def test_totp_login_blocks_replay_and_accepts_the_next_code(client):
    secret, used_code, _ = enable_totp(client)
    assert login(client).json()["error"]["code"] == "totp_required"
    assert login(client, code=used_code).status_code == 401
    next_code = pyotp.TOTP(secret).at(int(time.time()) + 30)
    assert login(client, code=next_code).status_code == 204


def test_recovery_code_works_once(client):
    _, _, codes = enable_totp(client)
    assert len(set(codes)) == auth_service.RECOVERY_CODE_COUNT
    assert login(client, code=codes[0]).status_code == 204
    assert login(client, code=codes[0]).status_code == 401


def test_enabling_totp_signs_out_other_sessions(client):
    old_token = client.cookies[SESSION_COOKIE]
    login(client)
    enable_totp(client)
    assert client.get("/api/auth/status").json()["totp_enabled"] is True
    client.cookies.clear()
    client.cookies.set(SESSION_COOKIE, old_token)
    assert client.get("/api/auth/status").json()["authenticated"] is False


def test_disabling_totp_needs_password_and_code(client):
    _, _, codes = enable_totp(client)
    url = "/api/auth/totp/disable"
    assert client.post(url, json={"password": "no", "code": codes[0]}).status_code == 403
    assert client.post(url, json={"password": PASSWORD, "code": "000"}).status_code == 403
    assert client.post(url, json={"password": PASSWORD, "code": codes[0]}).status_code == 204
    assert login(client).status_code == 204
