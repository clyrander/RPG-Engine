from __future__ import annotations

from fastapi import APIRouter, Request, Response

from app.dependencies import (
    SESSION_COOKIE,
    ClientIp,
    GlobalConn,
    SessionToken,
    SettingsDep,
)
from app.schemas.auth import (
    AuthStatus,
    CodeRequest,
    DisableTotpRequest,
    LoginRequest,
    PasswordRequest,
    RecoveryCodes,
    SetupRequest,
    TotpSetup,
)
from app.services import auth_service

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.get("/status")
def status(request: Request, conn: GlobalConn) -> AuthStatus:
    admin = auth_service.get_admin(conn)
    authenticated = auth_service.session_is_valid(
        conn, request.cookies.get(SESSION_COOKIE)
    )
    return AuthStatus(
        setup_required=admin is None,
        authenticated=authenticated,
        totp_enabled=bool(admin["totp_enabled"]) if admin and authenticated else None,
    )


@router.post("/setup", status_code=204)
def setup(body: SetupRequest, request: Request, conn: GlobalConn) -> None:
    auth_service.create_admin(
        conn,
        username=body.username,
        password=body.password,
        token=body.token,
        expected_token=request.app.state.setup_token,
    )
    request.app.state.setup_token = None


@router.post("/login", status_code=204)
def login(
    body: LoginRequest,
    response: Response,
    conn: GlobalConn,
    settings: SettingsDep,
    client_ip: ClientIp,
) -> None:
    token = auth_service.login(
        conn,
        username=body.username,
        password=body.password,
        code=body.code,
        client_ip=client_ip,
        session_days=settings.session_days,
    )
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=settings.session_days * 86400,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="strict",
        path="/",
    )


@router.post("/logout", status_code=204)
def logout(
    response: Response, conn: GlobalConn, settings: SettingsDep, token: SessionToken
) -> None:
    auth_service.logout(conn, token)
    response.delete_cookie(
        SESSION_COOKIE,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="strict",
        path="/",
    )


@router.post("/totp/setup")
def totp_setup(
    body: PasswordRequest, conn: GlobalConn, client_ip: ClientIp, _: SessionToken
) -> TotpSetup:
    return TotpSetup(
        **auth_service.begin_totp(conn, password=body.password, client_ip=client_ip)
    )


@router.post("/totp/confirm")
def totp_confirm(body: CodeRequest, conn: GlobalConn, token: SessionToken) -> RecoveryCodes:
    codes = auth_service.confirm_totp(conn, code=body.code, session_token=token)
    return RecoveryCodes(recovery_codes=codes)


@router.post("/totp/disable", status_code=204)
def totp_disable(
    body: DisableTotpRequest, conn: GlobalConn, client_ip: ClientIp, _: SessionToken
) -> None:
    auth_service.disable_totp(
        conn, password=body.password, code=body.code, client_ip=client_ip
    )
