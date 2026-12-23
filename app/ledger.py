"""Generic multi-account economic ledger: in-game time deltas, yield/cashflow accrual and LEDGER tags.

Nothing here is tied to a genre or scenario: accounts, currencies, balances, yields and cashflows
are all created dynamically from what the model emits in hidden tags.

Conventions:
- ``annual_yield_pct`` is stored as a percentage (5.0 == 5 %/yr). Accrual uses the fractional
  rate, i.e. balance * ((1 + (pct / 100) / 365) ** days - 1).
- ``daily_cashflow`` is a signed amount per in-game day (negative == burn).
- Time only accrues forward; a jump backwards (flashback, correction) is ignored.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Optional

import aiosqlite

from .database import get_db

logger = logging.getLogger("clyrander.ledger")

# Guard against absurd jumps caused by a misparsed date (e.g. year typo) blowing up balances.
MAX_DELTA_DAYS = 365 * 200
MAX_NAME_LENGTH = 80
MAX_CURRENCY_LENGTH = 24
MAX_DESC_LENGTH = 300

# --- tag parsing -------------------------------------------------------------

LEDGER_RE = re.compile(r"<!--\s*LEDGER\s*:(?P<body>.*?)-->", re.IGNORECASE | re.DOTALL)
LEDGER_FIELD_RE = re.compile(
    r"(?P<key>account|amount|currency|recurring_change|yield_pct|desc)\s*=\s*"
    r"(?:\"(?P<v1>[^\"]*)\"|\u201c(?P<v2>[^\u201d]*)\u201d|'(?P<v3>[^']*)')",
    re.IGNORECASE,
)
_NUMBER_RE = re.compile(r"[-+]?\d[\d,_]*(?:\.\d+)?|[-+]?\.\d+")


@dataclass
class LedgerOp:
    account: str
    amount: Optional[float] = None
    currency: Optional[str] = None
    recurring_change: Optional[float] = None
    yield_pct: Optional[float] = None
    desc: str = ""


def _parse_number(value: Optional[str]) -> Optional[float]:
    """Parse a loosely formatted number ("1,250.50", "-30", "+5") or return None."""
    if value is None:
        return None
    text = value.strip().replace("\u2212", "-")  # unicode minus
    m = _NUMBER_RE.search(text)
    if not m:
        return None
    try:
        return float(re.sub(r"[,_]", "", m.group(0)))
    except ValueError:
        return None


def parse_ledger_tags(raw: str) -> list[LedgerOp]:
    """Return every well-formed LEDGER operation in the order it appears."""
    ops: list[LedgerOp] = []
    for match in LEDGER_RE.finditer(raw or ""):
        fields: dict[str, str] = {}
        for m in LEDGER_FIELD_RE.finditer(match.group("body")):
            fields[m.group("key").lower()] = (m.group("v1") or m.group("v2") or m.group("v3") or "").strip()
        account = (fields.get("account") or "")[:MAX_NAME_LENGTH].strip()
        if not account:
            logger.warning("Ignoring LEDGER tag without account: %r", match.group(0)[:200])
            continue
        op = LedgerOp(
            account=account,
            amount=_parse_number(fields.get("amount")),
            currency=(fields.get("currency") or "")[:MAX_CURRENCY_LENGTH].strip() or None,
            recurring_change=_parse_number(fields.get("recurring_change")),
            yield_pct=_parse_number(fields.get("yield_pct")),
            desc=(fields.get("desc") or "")[:MAX_DESC_LENGTH],
        )
        if op.amount is None and op.recurring_change is None and op.yield_pct is None:
            logger.warning("Ignoring LEDGER tag with no amount/recurring_change: %r", match.group(0)[:200])
            continue
        ops.append(op)
    return ops


def strip_ledger_tags(text: str) -> str:
    """Remove LEDGER tags so they never reach rendered prose."""
    return LEDGER_RE.sub("", text or "")


# --- in-game date parsing ----------------------------------------------------

_MONTHS = {name: i for i, name in enumerate(
    ["january", "february", "march", "april", "may", "june", "july",
     "august", "september", "october", "november", "december"], start=1)}
_MONTHS.update({name[:3]: i for name, i in list(_MONTHS.items())})
_MONTHS["sept"] = 9
_MONTHS.update({"januari": 1, "februari": 2, "mars": 3, "maj": 5, "juni": 6, "juli": 7, "augusti": 8, "oktober": 10})
_MONTH_ALT = "|".join(sorted(_MONTHS, key=len, reverse=True))

_ISO_RE = re.compile(r"(?P<y>\d{1,6})-(?P<m>\d{1,2})-(?P<d>\d{1,2})"
                     r"(?:[T ](?P<H>\d{1,2}):(?P<M>\d{2})(?::(?P<S>\d{2}))?)?")
_SLASH_YMD_RE = re.compile(r"\b(?P<y>\d{4})[/.](?P<m>\d{1,2})[/.](?P<d>\d{1,2})\b")
# "March 5, 2024" / "Mar 5th 2024"
_MDY_RE = re.compile(rf"\b(?P<mon>{_MONTH_ALT})\.?\s+(?P<d>\d{{1,2}})(?:st|nd|rd|th)?,?\s+(?P<y>\d{{1,6}})\b",
                     re.IGNORECASE)
# "5 March 2024" / "5th of March, 2024"
_DMY_RE = re.compile(rf"\b(?P<d>\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?(?P<mon>{_MONTH_ALT})\.?,?\s+(?P<y>\d{{1,6}})\b",
                     re.IGNORECASE)
_CLOCK_RE = re.compile(r"\b(?P<H>\d{1,2}):(?P<M>\d{2})(?::\d{2})?\s*(?P<ampm>[ap]\.?m\.?)?", re.IGNORECASE)


def _safe_datetime(y: int, m: int, d: int, hh: int = 0, mm: int = 0, ss: int = 0) -> Optional[datetime]:
    try:
        return datetime(y, m, d, hh, mm, ss)
    except ValueError:
        return None


def _clock(text: str) -> tuple[int, int]:
    """Best-effort time-of-day from free text ("14:30", "9:15 pm"); midnight if absent."""
    m = _CLOCK_RE.search(text)
    if not m:
        return 0, 0
    hh, mm = int(m.group("H")), int(m.group("M"))
    ampm = (m.group("ampm") or "").lower().replace(".", "")
    if ampm == "pm" and hh < 12:
        hh += 12
    elif ampm == "am" and hh == 12:
        hh = 0
    if hh > 23 or mm > 59:
        return 0, 0
    return hh, mm


def parse_game_datetime(value: Optional[str]) -> Optional[datetime]:
    """Parse an in-game date string; None for non-calendar times ("Dusk", "Day 3")."""
    if not value:
        return None
    text = value.strip()
    try:  # full ISO 8601 (with optional offset); normalised to naive
        return datetime.fromisoformat(text.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        pass
    m = _ISO_RE.search(text)
    if m:
        if m["H"] is not None:
            hh, mm = int(m["H"]), int(m["M"])
        else:
            hh, mm = _clock(text[:m.start()] + " " + text[m.end():])
        return _safe_datetime(int(m["y"]), int(m["m"]), int(m["d"]), hh, mm, int(m["S"] or 0))
    for regex in (_SLASH_YMD_RE, _MDY_RE, _DMY_RE):
        m = regex.search(text)
        if m:
            groups = m.groupdict()
            month = int(groups["m"]) if "m" in groups else _MONTHS[groups["mon"].lower()]
            remainder = text[:m.start()] + " " + text[m.end():]
            return _safe_datetime(int(m["y"]), month, int(m["d"]), *_clock(remainder))
    return None


def parse_game_date(value: Optional[str]) -> Optional[date]:
    dt = parse_game_datetime(value)
    return dt.date() if dt else None


def days_between(old: Optional[str], new: Optional[str]) -> float:
    """Elapsed in-game days (fractional) from old to new; 0 if unparseable or not forward."""
    start, end = parse_game_datetime(old), parse_game_datetime(new)
    if not start or not end:
        return 0.0
    delta = (end - start).total_seconds() / 86400.0
    if delta <= 0:
        return 0.0
    if delta > MAX_DELTA_DAYS:
        logger.warning("Ignoring implausible in-game time jump of %.1f days (%r -> %r)", delta, old, new)
        return 0.0
    return delta


# --- persistence ---------------------------------------------------------------

@dataclass
class LedgerAccount:
    id: int
    thread_id: int
    name: str
    currency: str
    balance: float
    annual_yield_pct: float
    daily_cashflow: float
    is_primary: bool


def _account(row: aiosqlite.Row) -> LedgerAccount:
    return LedgerAccount(id=row["id"], thread_id=row["thread_id"], name=row["name"], currency=row["currency"],
                         balance=float(row["balance"] or 0.0),
                         annual_yield_pct=float(row["annual_yield_pct"] or 0.0),
                         daily_cashflow=float(row["daily_cashflow"] or 0.0),
                         is_primary=bool(row["is_primary"]))


async def list_accounts(thread_id: int) -> list[LedgerAccount]:
    async with get_db() as db:
        cur = await db.execute("SELECT * FROM ledger_accounts WHERE thread_id = ? "
                               "ORDER BY is_primary DESC, id ASC", (thread_id,))
        rows = await cur.fetchall()
    return [_account(r) for r in rows]


async def delete_account(thread_id: int, account_id: int) -> str:
    """Close a zero-balance account. Returns 'deleted', 'not_found' or 'nonzero'.

    Transactions cascade. If the closed account was primary, the oldest remaining account
    is promoted so the thread always keeps a primary account while it has any.
    """
    async with get_db() as db:
        cur = await db.execute("SELECT * FROM ledger_accounts WHERE id = ? AND thread_id = ?",
                               (account_id, thread_id))
        row = await cur.fetchone()
        if not row:
            return "not_found"
        acc = _account(row)
        if abs(acc.balance) >= 0.005:  # tolerate float dust from accrual
            return "nonzero"
        await db.execute("DELETE FROM ledger_accounts WHERE id = ?", (acc.id,))
        if acc.is_primary:
            await db.execute("UPDATE ledger_accounts SET is_primary = 1 WHERE id = "
                             "(SELECT id FROM ledger_accounts WHERE thread_id = ? ORDER BY id LIMIT 1)",
                             (thread_id,))
        await db.commit()
    logger.info("Thread %s: closed ledger account %r", thread_id, acc.name)
    return "deleted"


async def set_primary_account(thread_id: int, account_id: int) -> bool:
    """Mark one account as the thread's primary (shown in the header pill)."""
    async with get_db() as db:
        cur = await db.execute("SELECT 1 FROM ledger_accounts WHERE id = ? AND thread_id = ?",
                               (account_id, thread_id))
        if not await cur.fetchone():
            return False
        await db.execute("UPDATE ledger_accounts SET is_primary = (id = ?) WHERE thread_id = ?",
                         (account_id, thread_id))
        await db.commit()
    return True


async def list_transactions(account_id: int, limit: int = 50) -> list[dict]:
    async with get_db() as db:
        cur = await db.execute("SELECT * FROM ledger_transactions WHERE account_id = ? ORDER BY id DESC LIMIT ?",
                               (account_id, limit))
        rows = await cur.fetchall()
    return [dict(r) for r in rows]


async def _log_tx(db: aiosqlite.Connection, account: LedgerAccount, amount: float, tx_type: str,
                  description: str, in_game_date: Optional[str], currency: Optional[str] = None) -> None:
    await db.execute(
        "INSERT INTO ledger_transactions (account_id, amount, currency, tx_type, description, in_game_date, "
        "created_at) VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)",
        (account.id, amount, currency or account.currency, tx_type, description, in_game_date))


def compute_accrual(balance: float, annual_yield_pct: float, daily_cashflow: float,
                    days: float) -> tuple[float, float]:
    """Return (yield_amount, cashflow_amount) for an elapsed period of `days`."""
    if days <= 0:
        return 0.0, 0.0
    rate = annual_yield_pct / 100.0
    yield_amount = balance * ((1 + rate / 365.0) ** days - 1) if rate and balance else 0.0
    return yield_amount, daily_cashflow * days


async def apply_time_delta(thread_id: int, old_time: Optional[str], new_time: Optional[str]) -> float:
    """Accrue yield and cashflow on every account of the thread; returns the elapsed days applied."""
    days = days_between(old_time, new_time)
    if days <= 0:
        return 0.0
    async with get_db() as db:
        cur = await db.execute("SELECT * FROM ledger_accounts WHERE thread_id = ?", (thread_id,))
        accounts = [_account(r) for r in await cur.fetchall()]
        for acc in accounts:
            yield_amount, flow = compute_accrual(acc.balance, acc.annual_yield_pct, acc.daily_cashflow, days)
            if not yield_amount and not flow:
                continue
            period = f"{days:.4g} day(s): {old_time} -> {new_time}"
            if yield_amount:
                await _log_tx(db, acc, yield_amount, "yield",
                              f"Yield {acc.annual_yield_pct:g}%/yr over {period}", new_time)
            if flow:
                await _log_tx(db, acc, flow, "burn",
                              f"Daily cashflow {acc.daily_cashflow:+g}/day over {period}", new_time)
            await db.execute("UPDATE ledger_accounts SET balance = balance + ? WHERE id = ?",
                             (yield_amount + flow, acc.id))
        await db.commit()
    if accounts:
        logger.info("Thread %s: applied %.3f in-game day(s) to %d ledger account(s)",
                    thread_id, days, len(accounts))
    return days



async def _find_or_create(db: aiosqlite.Connection, thread_id: int, op: LedgerOp) -> Optional[LedgerAccount]:
    cur = await db.execute("SELECT * FROM ledger_accounts WHERE thread_id = ? AND name = ? COLLATE NOCASE "
                           "ORDER BY id LIMIT 1", (thread_id, op.account))
    row = await cur.fetchone()
    if row:
        return _account(row)
    currency = op.currency
    if not currency:  # fall back to the thread's primary account currency, if any
        cur = await db.execute("SELECT currency FROM ledger_accounts WHERE thread_id = ? "
                               "ORDER BY is_primary DESC, id ASC LIMIT 1", (thread_id,))
        prev = await cur.fetchone()
        currency = prev["currency"] if prev else None
    if not currency:
        logger.warning("Cannot create ledger account %r without a currency; tag ignored", op.account)
        return None
    cur = await db.execute("SELECT COUNT(*) FROM ledger_accounts WHERE thread_id = ?", (thread_id,))
    is_primary = (await cur.fetchone())[0] == 0
    cur = await db.execute("INSERT INTO ledger_accounts (thread_id, name, currency, is_primary) VALUES (?, ?, ?, ?)",
                           (thread_id, op.account, currency, int(is_primary)))
    logger.info("Thread %s: created ledger account %r (%s)", thread_id, op.account, currency)
    cur = await db.execute("SELECT * FROM ledger_accounts WHERE id = ?", (cur.lastrowid,))
    return _account(await cur.fetchone())


async def apply_ledger_ops(thread_id: int, ops: list[LedgerOp], in_game_date: Optional[str]) -> int:
    """Apply parsed LEDGER operations atomically; returns how many were applied."""
    if not ops:
        return 0
    applied = 0
    async with get_db() as db:
        for op in ops:
            acc = await _find_or_create(db, thread_id, op)
            if not acc:
                continue
            desc = op.desc or "Unspecified"
            if op.currency and op.currency.lower() != acc.currency.lower():
                logger.warning("LEDGER currency %r differs from account %r (%s); no conversion applied",
                               op.currency, acc.name, acc.currency)
            if op.amount:
                await db.execute("UPDATE ledger_accounts SET balance = balance + ? WHERE id = ?",
                                 (op.amount, acc.id))
                await _log_tx(db, acc, op.amount, "one_off", desc, in_game_date, op.currency)
            if op.recurring_change:
                await db.execute("UPDATE ledger_accounts SET daily_cashflow = COALESCE(daily_cashflow, 0) + ? "
                                 "WHERE id = ?", (op.recurring_change, acc.id))
                await _log_tx(db, acc, op.recurring_change, "recurring_adjust",
                              f"Daily cashflow {op.recurring_change:+g}/day: {desc}", in_game_date, op.currency)
            if op.yield_pct is not None:
                await db.execute("UPDATE ledger_accounts SET annual_yield_pct = ? WHERE id = ?",
                                 (op.yield_pct, acc.id))
            applied += 1
        await db.commit()
    return applied


# --- turn snapshots (undo support) -------------------------------------------------

async def capture_snapshot(thread_id: int) -> dict:
    """Serializable ledger state of a thread, used to undo a turn later."""
    accounts = await list_accounts(thread_id)
    async with get_db() as db:
        cur = await db.execute("SELECT COALESCE(MAX(id), 0) FROM ledger_transactions")
        max_tx_id = int((await cur.fetchone())[0])
    return {"accounts": [{"id": a.id, "name": a.name, "currency": a.currency, "balance": a.balance,
                          "annual_yield_pct": a.annual_yield_pct, "daily_cashflow": a.daily_cashflow,
                          "is_primary": a.is_primary} for a in accounts],
            "max_tx_id": max_tx_id}


def snapshot_accounts(thread_id: int, snapshot: dict) -> list[LedgerAccount]:
    return [LedgerAccount(thread_id=thread_id, **a) for a in snapshot.get("accounts", [])]


async def restore_snapshot(db: aiosqlite.Connection, thread_id: int, snapshot: dict) -> None:
    """Revert a thread's ledger to a captured state (caller commits).

    Transactions logged after the snapshot are removed, accounts created after it are dropped
    and the remaining accounts get their balances, yields and cashflows back.
    """
    accounts = snapshot.get("accounts", [])
    await db.execute("DELETE FROM ledger_transactions WHERE id > ? AND account_id IN "
                     "(SELECT id FROM ledger_accounts WHERE thread_id = ?)",
                     (int(snapshot.get("max_tx_id", 0)), thread_id))
    keep = [int(a["id"]) for a in accounts]
    if keep:
        placeholders = ",".join("?" * len(keep))
        await db.execute(f"DELETE FROM ledger_accounts WHERE thread_id = ? AND id NOT IN ({placeholders})",
                         (thread_id, *keep))
    else:  # note: "NOT IN (NULL)" would match nothing, so handle the empty case explicitly
        await db.execute("DELETE FROM ledger_accounts WHERE thread_id = ?", (thread_id,))
    for a in accounts:
        await db.execute("UPDATE ledger_accounts SET balance = ?, annual_yield_pct = ?, daily_cashflow = ?, "
                         "is_primary = ? WHERE id = ? AND thread_id = ?",
                         (a["balance"], a["annual_yield_pct"], a["daily_cashflow"], int(a["is_primary"]),
                          a["id"], thread_id))


# --- prompt context ------------------------------------------------------------

async def build_financial_context(thread_id: int, current_time: Optional[str],
                                  accounts: Optional[list[LedgerAccount]] = None) -> Optional[str]:
    """Concise state block for the system prompt, or None when the thread has no accounts.

    Pass ``accounts`` to describe a historical state (e.g. a turn snapshot) instead of the live one.
    """
    if accounts is None:
        accounts = await list_accounts(thread_id)
    if not accounts:
        return None
    lines = [f"[FINANCIAL STATE | Date: {current_time or 'unknown'}]"]
    for a in accounts:
        lines.append(f"- {a.name}: {a.balance:,.2f} {a.currency} "
                     f"(Daily flow: {a.daily_cashflow:+,.2f}, Yield: {a.annual_yield_pct:g}%/yr)")
    return "\n".join(lines)
