"""Single-admin authentication: passwords, sessions, TOTP and login throttling."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
import time
from datetime import UTC, datetime, timedelta

import pyotp
import segno

from app.db.connection import transaction, utc_now
from app.errors import AppError, Conflict, Forbidden, NotAuthenticated, TooManyAttempts

SCRYPT_N, SCRYPT_R, SCRYPT_P = 2**15, 8, 1
SCRYPT_MAXMEM = 128 * 1024 * 1024

MAX_ATTEMPTS = 5
ATTEMPT_WINDOW = timedelta(minutes=15)

TOTP_PERIOD = 30
TOTP_ISSUER = "RPG Engine"
RECOVERY_CODE_COUNT = 10


class TotpRequired(NotAuthenticated):
    code = "totp_required"


def _time_from_now(delta: timedelta) -> str:
    return (datetime.now(UTC) + delta).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _digest(value: str) -> str:
    """For high-entropy random tokens only; passwords use scrypt."""
    return hashlib.sha256(value.encode()).hexdigest()


# --- Passwords ---------------------------------------------------------------


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    key = hashlib.scrypt(
        password.encode(),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        maxmem=SCRYPT_MAXMEM,
    )
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt.hex()}${key.hex()}"


def verify_password(password: str, stored: str) -> bool:
    _, n, r, p, salt, expected = stored.split("$")
    key = hashlib.scrypt(
        password.encode(),
        salt=bytes.fromhex(salt),
        n=int(n),
        r=int(r),
        p=int(p),
        maxmem=SCRYPT_MAXMEM,
    )
    return hmac.compare_digest(key, bytes.fromhex(expected))


# --- Admin account -----------------------------------------------------------


def get_admin(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM admin WHERE id = 1").fetchone()


def _require_admin(conn: sqlite3.Connection) -> sqlite3.Row:
    admin = get_admin(conn)
    if admin is None:
        raise Conflict("Create the admin account first")
    return admin


def create_admin(
    conn: sqlite3.Connection,
    *,
    username: str,
    password: str,
    token: str,
    expected_token: str | None,
) -> None:
    if get_admin(conn) is not None:
        raise Conflict("The admin account already exists")
    if expected_token is None or not hmac.compare_digest(
        token.encode(), expected_token.encode()
    ):
        raise Forbidden("The setup token is incorrect")
    password_hash = hash_password(password)
    try:
        conn.execute(
            "INSERT INTO admin (id, username, password_hash, created_at) VALUES (1, ?, ?, ?)",
            (username, password_hash, utc_now()),
        )
    except sqlite3.IntegrityError as exc:
        raise Conflict("The admin account already exists") from exc


# --- Throttling --------------------------------------------------------------


def _reserve_attempt(conn: sqlite3.Connection, client_ip: str) -> None:
    """Count the attempt before checking it, so parallel guesses cannot slip past."""
    with transaction(conn):
        conn.execute(
            "DELETE FROM login_attempts WHERE attempted_at < ?",
            (_time_from_now(-ATTEMPT_WINDOW),),
        )
        used = conn.execute(
            "SELECT COUNT(*) FROM login_attempts WHERE client_ip = ?", (client_ip,)
        ).fetchone()[0]
        if used >= MAX_ATTEMPTS:
            raise TooManyAttempts(
                "Too many failed attempts. Try again later.",
                headers={"Retry-After": str(int(ATTEMPT_WINDOW.total_seconds()))},
            )
        conn.execute(
            "INSERT INTO login_attempts (client_ip, attempted_at) VALUES (?, ?)",
            (client_ip, utc_now()),
        )


def _clear_attempts(conn: sqlite3.Connection, client_ip: str) -> None:
    conn.execute("DELETE FROM login_attempts WHERE client_ip = ?", (client_ip,))


# --- Second factor -----------------------------------------------------------


def _matching_totp_step(secret: str, code: str) -> int | None:
    """Return the matching time step, allowing one step of clock drift."""
    totp = pyotp.TOTP(secret, interval=TOTP_PERIOD)
    now_step = int(time.time()) // TOTP_PERIOD
    for step in (now_step, now_step - 1, now_step + 1):
        if hmac.compare_digest(totp.generate_otp(step).encode(), code.encode()):
            return step
    return None


def _consume_totp(conn: sqlite3.Connection, secret: str, code: str) -> bool:
    step = _matching_totp_step(secret, code)
    if step is None:
        return False
    # The condition makes each code usable once, even for simultaneous requests.
    cursor = conn.execute(
        "UPDATE admin SET totp_last_step = ? WHERE id = 1 AND totp_last_step < ?",
        (step, step),
    )
    return cursor.rowcount == 1


def _consume_recovery_code(conn: sqlite3.Connection, code: str) -> bool:
    normalised = code.replace("-", "").lower()
    cursor = conn.execute(
        "DELETE FROM recovery_codes WHERE code_hash = ?", (_digest(normalised),)
    )
    return cursor.rowcount == 1


def _verify_second_factor(conn: sqlite3.Connection, secret: str, code: str) -> bool:
    cleaned = code.replace(" ", "")
    return _consume_totp(conn, secret, cleaned) or _consume_recovery_code(conn, cleaned)


def begin_totp(
    conn: sqlite3.Connection, *, password: str, client_ip: str
) -> dict[str, str]:
    """Store a pending secret. 2FA stays off until confirm_totp succeeds."""
    admin = _require_admin(conn)
    if admin["totp_enabled"]:
        raise Conflict("Two-factor authentication is already enabled")
    _reserve_attempt(conn, client_ip)
    if not verify_password(password, admin["password_hash"]):
        raise Forbidden("The password is incorrect")
    _clear_attempts(conn, client_ip)

    secret = pyotp.random_base32()
    cursor = conn.execute(
        "UPDATE admin SET totp_secret = ? WHERE id = 1 AND totp_enabled = 0", (secret,)
    )
    if cursor.rowcount != 1:
        raise Conflict("Two-factor authentication is already enabled")
    uri = pyotp.TOTP(secret).provisioning_uri(admin["username"], issuer_name=TOTP_ISSUER)
    return {"secret": secret, "qr_svg": segno.make(uri).svg_data_uri(scale=5, light="#fff")}


def confirm_totp(
    conn: sqlite3.Connection, *, code: str, session_token: str
) -> list[str]:
    """Enable 2FA, sign out other sessions and return the one-time recovery codes."""
    codes = [secrets.token_hex(8) for _ in range(RECOVERY_CODE_COUNT)]
    with transaction(conn):
        admin = _require_admin(conn)
        if admin["totp_enabled"]:
            raise Conflict("Two-factor authentication is already enabled")
        if not admin["totp_secret"]:
            raise Conflict("Start two-factor setup first")
        if not _consume_totp(conn, admin["totp_secret"], code.replace(" ", "")):
            raise AppError("The code is incorrect")
        conn.execute("UPDATE admin SET totp_enabled = 1 WHERE id = 1")
        conn.execute("DELETE FROM recovery_codes")
        conn.executemany(
            "INSERT INTO recovery_codes (code_hash) VALUES (?)",
            [(_digest(item),) for item in codes],
        )
        conn.execute(
            "DELETE FROM sessions WHERE token_hash != ?", (_digest(session_token),)
        )
    return ["-".join(item[i : i + 4] for i in range(0, 16, 4)) for item in codes]


def disable_totp(
    conn: sqlite3.Connection, *, password: str, code: str, client_ip: str
) -> None:
    admin = _require_admin(conn)
    if not admin["totp_enabled"]:
        raise Conflict("Two-factor authentication is not enabled")
    _reserve_attempt(conn, client_ip)
    if not verify_password(password, admin["password_hash"]) or not _verify_second_factor(
        conn, admin["totp_secret"], code
    ):
        raise Forbidden("The password or code is incorrect")
    with transaction(conn):
        conn.execute("UPDATE admin SET totp_enabled = 0, totp_secret = NULL WHERE id = 1")
        conn.execute("DELETE FROM recovery_codes")
        _clear_attempts(conn, client_ip)


# --- Login and sessions ------------------------------------------------------


def login(
    conn: sqlite3.Connection,
    *,
    username: str,
    password: str,
    code: str | None,
    client_ip: str,
    session_days: int,
) -> str:
    """Check credentials and return a new session token."""
    admin = _require_admin(conn)
    _reserve_attempt(conn, client_ip)

    # Always run scrypt, so timing does not reveal whether the username was right.
    password_ok = verify_password(password, admin["password_hash"])
    username_ok = hmac.compare_digest(username.encode(), admin["username"].encode())
    if not (password_ok and username_ok):
        raise NotAuthenticated("The username, password or code is incorrect")

    if admin["totp_enabled"]:
        if not code:
            raise TotpRequired("Enter your two-factor code")
        if not _verify_second_factor(conn, admin["totp_secret"], code):
            raise NotAuthenticated("The username, password or code is incorrect")

    _clear_attempts(conn, client_ip)
    token = secrets.token_urlsafe(32)
    with transaction(conn):
        conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (utc_now(),))
        conn.execute(
            "INSERT INTO sessions (token_hash, created_at, expires_at) VALUES (?, ?, ?)",
            (_digest(token), utc_now(), _time_from_now(timedelta(days=session_days))),
        )
    return token


def session_is_valid(conn: sqlite3.Connection, token: str | None) -> bool:
    if not token:
        return False
    row = conn.execute(
        "SELECT 1 FROM sessions WHERE token_hash = ? AND expires_at > ?",
        (_digest(token), utc_now()),
    ).fetchone()
    return row is not None


def logout(conn: sqlite3.Connection, token: str) -> None:
    conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_digest(token),))
