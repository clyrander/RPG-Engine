from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, StringConstraints

from app.schemas.common import StrictModel

Username = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)
]
NewPassword = Annotated[str, StringConstraints(min_length=12, max_length=256)]
Password = Annotated[str, StringConstraints(min_length=1, max_length=256)]
Code = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=32)]


class SetupRequest(StrictModel):
    token: Annotated[str, StringConstraints(strip_whitespace=True, max_length=128)]
    username: Username
    password: NewPassword


class LoginRequest(StrictModel):
    username: Username
    password: Password
    code: Code | None = None


class PasswordRequest(StrictModel):
    password: Password


class CodeRequest(StrictModel):
    code: Code


class DisableTotpRequest(StrictModel):
    password: Password
    code: Code


class AuthStatus(BaseModel):
    setup_required: bool
    authenticated: bool
    # Only revealed to a signed-in admin.
    totp_enabled: bool | None = None


class TotpSetup(BaseModel):
    secret: str
    qr_svg: str


class RecoveryCodes(BaseModel):
    recovery_codes: list[str]
