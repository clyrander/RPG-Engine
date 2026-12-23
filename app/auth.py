"""Password hashing, TOTP helpers, and signed cookie sessions."""

from __future__ import annotations

import base64
import io
import logging
import os
import secrets
from typing import Optional

import pyotp
import qrcode
from fastapi import Request, Response
from itsdangerous import BadSignature, URLSafeTimedSerializer
from passlib.context import CryptContext

from .database import DATA_DIR
from .models import User, get_user_by_id

logger = logging.getLogger("clyrander.auth")

SESSION_COOKIE = "clyrander_session"
SESSION_MAX_AGE = 60 * 60 * 24 * 30  # 30 days
TOTP_ISSUER = "Clyrander RP Engine"

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
# Used to equalize login timing when the username does not exist.
DUMMY_HASH = pwd_context.hash("clyrander-dummy-password")


def _load_secret_key() -> str:
    """Use SECRET_KEY from env, otherwise persist a generated key in the data dir."""
    env_key = os.getenv("SECRET_KEY")
    if env_key:
        return env_key
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    key_file = DATA_DIR / ".secret_key"
    if key_file.exists():
        return key_file.read_text().strip()
    key = secrets.token_urlsafe(64)
    key_file.write_text(key)
    os.chmod(key_file, 0o600)
    logger.info("Generated new session secret key at %s", key_file)
    return key


_serializer = URLSafeTimedSerializer(_load_secret_key(), salt="clyrander-session")
COOKIE_SECURE = os.getenv("COOKIE_SECURE", "false").lower() == "true"


# --- passwords -------------------------------------------------------------

def hash_password(password: str) -> str:
    return pwd_context.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return pwd_context.verify(password, password_hash)
    except ValueError:
        return False


# --- TOTP ------------------------------------------------------------------

def generate_totp_secret() -> str:
    return pyotp.random_base32()


def verify_totp(secret: str, code: str) -> bool:
    code = (code or "").strip().replace(" ", "")
    if not (code.isdigit() and len(code) == 6):
        return False
    return pyotp.TOTP(secret).verify(code, valid_window=1)


def totp_qr_data_uri(secret: str, username: str) -> str:
    """Return a base64 PNG data URI of the provisioning QR code."""
    uri = pyotp.TOTP(secret).provisioning_uri(name=username, issuer_name=TOTP_ISSUER)
    img = qrcode.make(uri, box_size=6, border=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


# --- signed data (sessions + setup wizard state) ---------------------------

def sign(data: dict) -> str:
    return _serializer.dumps(data)


def unsign(token: Optional[str], max_age: int = SESSION_MAX_AGE) -> Optional[dict]:
    if not token:
        return None
    try:
        return _serializer.loads(token, max_age=max_age)
    except BadSignature:
        return None


def set_cookie(response: Response, name: str, value: str, max_age: int) -> None:
    response.set_cookie(
        name, value, max_age=max_age, httponly=True, samesite="lax", secure=COOKIE_SECURE, path="/"
    )


def create_session(response: Response, user: User) -> None:
    set_cookie(response, SESSION_COOKIE, sign({"uid": user.id}), SESSION_MAX_AGE)


def clear_session(response: Response) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/")


async def get_current_user(request: Request) -> Optional[User]:
    data = unsign(request.cookies.get(SESSION_COOKIE))
    if not data or "uid" not in data:
        return None
    return await get_user_by_id(int(data["uid"]))
