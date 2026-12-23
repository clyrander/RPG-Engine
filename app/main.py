"""FastAPI entrypoint for clyrander-rp-engine."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import auth, campaign, campaign_tags, images, ledger, llm, models, rpg
from .database import IMAGES_DIR, init_db
from .system_prompt import DEFAULT_SYSTEM_PROMPT, build_system_prompt, format_lore_line

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("clyrander.main")

BASE_DIR = Path(__file__).resolve().parent
SETUP_COOKIE = "clyrander_setup"
SETUP_MAX_AGE = 60 * 30  # wizard state valid for 30 minutes
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")
MIN_PASSWORD_LENGTH = 10
PUBLIC_PREFIXES = ("/static/", "/setup", "/healthz")
# Exact paths reachable without a session (prevents /login <-> /setup redirect loops).
PUBLIC_PATHS = {"/login", "/logout"}


def _is_public(path: str) -> bool:
    return path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIXES)


@asynccontextmanager
async def lifespan(_: FastAPI):
    await init_db()
    yield


app = FastAPI(title="Clyrander RP Engine", lifespan=lifespan, docs_url=None, redoc_url=None)
# Generated images live on the data volume; this mount must precede the generic /static mount.
IMAGES_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static/images", StaticFiles(directory=IMAGES_DIR), name="images")
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=BASE_DIR / "templates")


def _static_version() -> str:
    """Content hash of the JS/CSS assets, appended as ?v= so browsers drop stale cached copies."""
    digest = hashlib.sha256()
    for name in ("app.js", "app.css"):
        path = BASE_DIR / "static" / name
        if path.is_file():
            digest.update(path.read_bytes())
    return digest.hexdigest()[:12]


templates.env.globals["static_version"] = _static_version()


def redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def render(request: Request, name: str, status_code: int = 200, **ctx) -> HTMLResponse:
    return templates.TemplateResponse(request, name, ctx, status_code=status_code)


def _images_configured(config: images.ImageConfig) -> bool:
    """True if the chosen provider has what it needs: ComfyUI a URL and workflow, the others an API key."""
    if config.provider == "comfyui":
        return bool(config.comfyui_base_url and config.comfyui_workflow_path)
    return config.enabled and bool(config.api_key)


@app.middleware("http")
async def setup_guard(request: Request, call_next):
    """Force /setup until the wizard is finished, then require a session everywhere else.

    /login is always reachable: setup step 2 sends an existing admin there to sign in.
    """
    path = request.url.path
    # Generated images are private story material: require a session, unlike CSS/JS assets.
    if path.startswith("/static/images/"):
        if not await auth.get_current_user(request):
            return Response(status_code=401)
        return await call_next(request)
    if _is_public(path):
        return await call_next(request)
    if not await models.is_setup_completed():
        return redirect("/setup")
    if not await auth.get_current_user(request):
        if path == "/api" or path.startswith("/api/"):
            return JSONResponse({"error": "Not authenticated."}, status_code=401)
        return redirect("/login")
    return await call_next(request)


@app.get("/healthz")
async def healthz():
    return {"status": "ok"}


# --- Setup wizard ----------------------------------------------------------

async def _setup_step() -> int:
    """Return the current wizard step, or 0 when setup is locked."""
    if await models.is_setup_completed():
        return 0
    return 1 if await models.count_users() == 0 else 2


def _setup_state(request: Request) -> dict:
    """Get (or create) the pending TOTP secret held in a signed cookie."""
    state = auth.unsign(request.cookies.get(SETUP_COOKIE), max_age=SETUP_MAX_AGE)
    if not state or "secret" not in state:
        state = {"secret": auth.generate_totp_secret()}
    return state


def _render_step1(request: Request, state: dict, error: str | None = None,
                  username: str = "", status_code: int = 200) -> HTMLResponse:
    resp = render(
        request, "setup.html", status_code=status_code, step=1, error=error, username=username,
        qr_data_uri=auth.totp_qr_data_uri(state["secret"], "Master Admin"),
        totp_secret=state["secret"], min_password_length=MIN_PASSWORD_LENGTH,
    )
    auth.set_cookie(resp, SETUP_COOKIE, auth.sign(state), SETUP_MAX_AGE)
    return resp


def _render_step2(request: Request, settings: dict, error: str | None = None,
                  status_code: int = 200) -> HTMLResponse:
    return render(request, "setup.html", status_code=status_code, step=2, error=error,
                  settings=settings, needs_login=False)


@app.get("/setup", response_class=HTMLResponse)
async def setup_page(request: Request):
    step = await _setup_step()
    if step == 0:
        return redirect("/")
    if step == 1:
        return _render_step1(request, _setup_state(request))
    if not await auth.get_current_user(request):
        # Admin exists but this browser has no session: require login to finish.
        return render(request, "setup.html", step=2, needs_login=True, settings={}, error=None)
    return _render_step2(request, await models.get_all_settings())


@app.post("/setup/admin")
async def setup_admin(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    password_confirm: str = Form(...),
    totp_code: str = Form(...),
):
    if await _setup_step() != 1:
        return redirect("/setup")
    state = _setup_state(request)
    username = username.strip()

    error = None
    if not USERNAME_RE.match(username):
        error = "Username must be 3-32 characters: letters, digits, dot, dash or underscore."
    elif len(password) < MIN_PASSWORD_LENGTH:
        error = f"Password must be at least {MIN_PASSWORD_LENGTH} characters."
    elif password != password_confirm:
        error = "Passwords do not match."
    elif not auth.verify_totp(state["secret"], totp_code):
        error = "Invalid authenticator code. Check that your device clock is correct and try again."
    if error:
        return _render_step1(request, state, error=error, username=username, status_code=400)

    user_id = await models.create_user(username, auth.hash_password(password), state["secret"])
    user = await models.get_user_by_id(user_id)
    logger.info("Master admin '%s' created during setup", username)

    resp = redirect("/setup")
    resp.delete_cookie(SETUP_COOKIE, path="/")
    auth.create_session(resp, user)
    return resp


@app.post("/setup/llm")
async def setup_llm(
    request: Request,
    llm_api_key: str = Form(""),
    llm_base_url: str = Form("https://openrouter.ai/api/v1"),
    llm_model: str = Form("deepseek/deepseek-chat"),
):
    if await _setup_step() != 2 or not await auth.get_current_user(request):
        return redirect("/setup")
    llm_base_url, llm_model = llm_base_url.strip(), llm_model.strip()
    submitted = {"llm_api_key": llm_api_key, "llm_base_url": llm_base_url, "llm_model": llm_model}
    if not llm_base_url.startswith(("http://", "https://")):
        return _render_step2(request, submitted, status_code=400,
                             error="Base URL must start with http:// or https://.")
    if not llm_model:
        return _render_step2(request, submitted, status_code=400, error="Model ID is required.")

    await models.set_settings({
        "llm_provider": "openrouter",
        "llm_api_key": llm_api_key.strip(),
        "llm_base_url": llm_base_url.rstrip("/"),
        "llm_model": llm_model,
        "setup_completed": "true",
    })
    logger.info("Setup completed; /setup is now locked")
    return redirect("/")


# --- Authentication --------------------------------------------------------

@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    if await auth.get_current_user(request):
        return redirect("/")
    return render(request, "login.html", error=None, username="")


@app.post("/login")
async def login(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    totp_code: str = Form(...),
):
    user = await models.get_user_by_username(username.strip())
    # Always run a bcrypt verification to keep timing uniform for unknown users.
    password_ok = auth.verify_password(password, user.password_hash if user else auth.DUMMY_HASH)
    if not (user and password_ok and auth.verify_totp(user.totp_secret, totp_code)):
        logger.warning("Failed login attempt for username '%s'", username.strip()[:64])
        return render(request, "login.html", status_code=401, username=username,
                      error="Invalid username, password, or authenticator code.")
    logger.info("User '%s' logged in", user.username)
    resp = redirect("/")
    auth.create_session(resp, user)
    return resp


@app.api_route("/logout", methods=["GET", "POST"])
async def logout():
    resp = redirect("/login")
    auth.clear_session(resp)
    return resp


# --- Protected pages -------------------------------------------------------

@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    user = await auth.get_current_user(request)
    if not user:
        return redirect("/login")
    thread = None
    requested = request.query_params.get("thread", "")
    if requested.isdigit():
        thread = await models.get_thread(int(requested), user.id)
    if thread is None:
        thread = await models.get_or_create_default_thread(user.id)
    messages = await models.list_messages(thread.id)
    image_config = await images.load_config()
    return render(request, "index.html", user=user, settings=await models.get_all_settings(),
                  thread=thread, threads=await models.list_threads(user.id),
                  location_entry=await models.find_lore_entry_by_name(thread.current_location, thread_id=thread.id),
                  images_enabled=_images_configured(image_config),
                  messages=[m.to_dict() for m in messages if m.role != "system"])


@app.get("/threads/{thread_id}/party", response_class=HTMLResponse)
async def party_page(thread_id: int, request: Request):
    """Character creator and party overview; only party_rpg threads have one."""
    user = await auth.get_current_user(request)
    if not user:
        return redirect("/login")
    thread = await models.get_thread(thread_id, user.id)
    if not thread:
        return redirect("/")
    if thread.mode != "party_rpg":
        return redirect(f"/?thread={thread.id}")
    return render(request, "party.html", user=user, settings=await models.get_all_settings(), thread=thread,
                  location_entry=await models.find_lore_entry_by_name(thread.current_location, thread_id=thread.id))


@app.get("/threads/{thread_id}/world", response_class=HTMLResponse)
async def world_page(thread_id: int, request: Request):
    """World creator and map; only party_rpg threads have one."""
    user = await auth.get_current_user(request)
    if not user:
        return redirect("/login")
    thread = await models.get_thread(thread_id, user.id)
    if not thread:
        return redirect("/")
    if thread.mode != "party_rpg":
        return redirect(f"/?thread={thread.id}")
    return render(request, "world.html", user=user, settings=await models.get_all_settings(), thread=thread,
                  location_entry=await models.find_lore_entry_by_name(thread.current_location, thread_id=thread.id))


async def _campaign_page(request: Request, thread_id: int, template: str) -> Response:
    """A page that only party_rpg threads have; its data is loaded from the JSON API."""
    user = await auth.get_current_user(request)
    if not user:
        return redirect("/login")
    thread = await models.get_thread(thread_id, user.id)
    if not thread:
        return redirect("/")
    if thread.mode != "party_rpg":
        return redirect(f"/?thread={thread.id}")
    return render(request, template, user=user, settings=await models.get_all_settings(), thread=thread,
                  item_categories=campaign_tags.ITEM_CATEGORIES, clue_types=campaign_tags.CLUE_TYPES,
                  location_entry=await models.find_lore_entry_by_name(thread.current_location, thread_id=thread.id))


@app.get("/threads/{thread_id}/inventory", response_class=HTMLResponse)
async def inventory_page(thread_id: int, request: Request):
    """Party silver and everyone's items."""
    return await _campaign_page(request, thread_id, "inventory.html")


@app.get("/threads/{thread_id}/journal", response_class=HTMLResponse)
async def journal_page(thread_id: int, request: Request):
    """Discovered clues and documents, kept apart from the Codex."""
    return await _campaign_page(request, thread_id, "journal.html")


# --- Narrative API (JSON) --------------------------------------------------

MAX_MESSAGE_LENGTH = 8000
THREAD_MODES = ("narrative", "party_rpg")


def _json_error(message: str, status_code: int) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status_code)


@app.post("/api/threads")
async def api_create_thread(request: Request):
    user = await auth.get_current_user(request)
    if not user:
        return _json_error("Not authenticated.", 401)
    try:
        body = await request.json()
    except ValueError:
        body = {}
    title = str((body or {}).get("title", "")).strip()[:120] or None
    mode = (body or {}).get("mode", "narrative")
    if mode not in THREAD_MODES:
        return _json_error(f"Mode must be one of: {', '.join(THREAD_MODES)}.", 400)
    thread = await models.create_thread(user.id, title, mode)
    logger.info("Thread %s (%s) created by '%s'", thread.id, thread.mode, user.username)
    return {"id": thread.id, "title": thread.title, "mode": thread.mode, "status": thread.status()}


LEDGER_RECENT_TX = 15


@app.get("/api/threads/{thread_id}/ledger")
async def api_thread_ledger(thread_id: int, request: Request):
    user = await auth.get_current_user(request)
    if not user:
        return _json_error("Not authenticated.", 401)
    thread = await models.get_thread(thread_id, user.id)
    if not thread:
        return _json_error("Thread not found.", 404)
    accounts = await ledger.list_accounts(thread.id)
    transactions: list[dict] = []
    for acc in accounts:
        for tx in await ledger.list_transactions(acc.id, limit=LEDGER_RECENT_TX):
            transactions.append({"id": tx["id"], "account": acc.name, "amount": tx["amount"],
                                 "currency": tx["currency"], "tx_type": tx["tx_type"],
                                 "description": tx["description"], "in_game_date": tx["in_game_date"],
                                 "created_at": tx["created_at"]})
    # Ids are global and monotonically increasing, so they give a stable cross-account order.
    transactions.sort(key=lambda t: t["id"], reverse=True)
    return {
        "accounts": [{"id": a.id, "name": a.name, "balance": a.balance, "currency": a.currency,
                      "daily_cashflow": a.daily_cashflow, "annual_yield_pct": a.annual_yield_pct,
                      "is_primary": a.is_primary} for a in accounts],
        "transactions": transactions[:LEDGER_RECENT_TX],
    }


@app.delete("/api/threads/{thread_id}/ledger/accounts/{account_id}")
async def api_delete_ledger_account(thread_id: int, account_id: int, request: Request):
    """Close (remove) a story account; only allowed when its balance is 0."""
    user = await auth.get_current_user(request)
    if not user:
        return _json_error("Not authenticated.", 401)
    thread = await models.get_thread(thread_id, user.id)
    if not thread:
        return _json_error("Thread not found.", 404)
    result = await ledger.delete_account(thread.id, account_id)
    if result == "not_found":
        return _json_error("Account not found.", 404)
    if result == "nonzero":
        return _json_error("Only accounts with a 0 balance can be closed.", 409)
    return {"deleted": account_id}


@app.post("/api/threads/{thread_id}/ledger/accounts/{account_id}/primary")
async def api_set_primary_ledger_account(thread_id: int, account_id: int, request: Request):
    """Pin the account shown in the header ledger pill."""
    user = await auth.get_current_user(request)
    if not user:
        return _json_error("Not authenticated.", 401)
    thread = await models.get_thread(thread_id, user.id)
    if not thread:
        return _json_error("Thread not found.", 404)
    if not await ledger.set_primary_account(thread.id, account_id):
        return _json_error("Account not found.", 404)
    return {"primary": account_id}


@app.patch("/api/threads/{thread_id}/messages/{message_id}")
async def api_update_message_text(thread_id: int, message_id: int, request: Request):
    """Edit a narrator reply's text in place (no regeneration, no status/ledger changes).

    Hidden STATUS/LEDGER tags from the original raw reply are kept so the model's own
    history stays consistent on later turns.
    """
    user = await auth.get_current_user(request)
    if not user:
        return _json_error("Not authenticated.", 401)
    thread = await models.get_thread(thread_id, user.id)
    if not thread:
        return _json_error("Thread not found.", 404)
    msg = await models.get_message_for_user(message_id, user.id)
    if not msg or msg.thread_id != thread.id:
        return _json_error("Message not found.", 404)
    if msg.role != "assistant":
        return _json_error("Only narrator messages can be edited in place.", 400)
    try:
        body = await request.json()
    except ValueError:
        return _json_error("Invalid JSON body.", 400)
    content = str((body or {}).get("content", "")).replace("\r\n", "\n").strip()
    if not content:
        return _json_error("Message cannot be empty.", 400)
    if len(content) > MAX_MESSAGE_LENGTH * 4:
        return _json_error("Message is too long.", 400)
    # Strip any tags the user typed so they cannot inject state, then re-append the originals.
    content = ledger.strip_ledger_tags(llm.STATUS_RE.sub("", content)).strip()
    raw = msg.raw_content or ""
    hidden = [m.group(0) for m in llm.STATUS_RE.finditer(raw)] + [m.group(0) for m in ledger.LEDGER_RE.finditer(raw)]
    if thread.mode == "party_rpg":
        content, _ = campaign_tags.parse_campaign_tags(content)
        hidden += [m.group(0) for m in campaign_tags.CAMPAIGN_TAG_RE.finditer(raw)]
        if not content:
            return _json_error("Message cannot be empty.", 400)
    raw_content = content + ("\n\n" + "\n".join(hidden) if hidden else "")
    updated = await models.update_message_content(msg.id, content, raw_content)
    logger.info("Thread %s: narrator message %s edited in place", thread.id, msg.id)
    return {"message": updated.to_dict()}


@app.post("/api/threads/{thread_id}/messages")
async def api_send_message(thread_id: int, request: Request):
    user = await auth.get_current_user(request)
    if not user:
        return _json_error("Not authenticated.", 401)
    thread = await models.get_thread(thread_id, user.id)
    if not thread:
        return _json_error("Thread not found.", 404)
    try:
        body = await request.json()
    except ValueError:
        return _json_error("Invalid JSON body.", 400)
    content = str((body or {}).get("content", "")).strip()
    if not content:
        return _json_error("Message cannot be empty.", 400)
    if len(content) > MAX_MESSAGE_LENGTH:
        return _json_error(f"Message is too long (max {MAX_MESSAGE_LENGTH} characters).", 400)
    return await _run_turn(user, thread, content)


# --- Codex lore for the chat context ---------------------------------------

LORE_SCAN_MESSAGES = 6        # recent history messages scanned for Codex triggers
MAX_LORE_ENTRIES = 6          # Codex entries injected per turn
MAX_LORE_CHARS = 4000         # total characters of injected lore lines
MIN_NAME_PART_LENGTH = 3
# Name parts that are too generic to trigger an entry on their own (full names still match).
LORE_STOPWORDS = frozenset({
    "och", "att", "den", "det", "för", "med", "som", "till", "från", "av",
    "the", "and", "for", "with", "from", "of",
    "von", "van", "der", "den", "des", "del", "della", "zum", "zur", "und", "bin", "ibn",
    "mrs", "sir", "lord", "lady", "saint",
})


def _lore_terms(entry: models.LoreEntry) -> list[str]:
    """Casefolded trigger terms: full name, significant name parts, and keywords."""
    name = " ".join(entry.name.split()).casefold()
    terms = [name] if name else []
    for part in re.split(r"[^\w'-]+", name):
        part = part.strip("'-")
        if len(part) >= MIN_NAME_PART_LENGTH and part not in LORE_STOPWORDS:
            terms.append(part)
    terms += [" ".join(k.split()).casefold() for k in entry.keyword_list]
    return list(dict.fromkeys(t for t in terms if t))


def _mentions(haystack: str, terms: list[str]) -> bool:
    """True if any term occurs in the (casefolded) haystack as a whole word/phrase."""
    return any(re.search(rf"(?<!\w){re.escape(t)}(?!\w)", haystack) for t in terms)


async def _match_lore_for_chat(new_message: str, history: list[models.Message],
                               location: Optional[str], thread_id: int) -> list[models.LoreEntry]:
    """The thread's own and global Codex entries relevant to this turn, in priority order.

    Priority: the thread's current location, then entries mentioned in the new user message,
    then entries mentioned in the most recent history messages (newest first). Only entries
    with a description (long_desc, falling back to short_desc) are returned, capped by
    MAX_LORE_ENTRIES and MAX_LORE_CHARS.
    """
    entries = [e for e in await models.list_lore_entries(thread_id=thread_id, include_global=True) if e.context_desc]
    if not entries:
        return []
    recent = [m.content or "" for m in history if m.role in ("user", "assistant")][-LORE_SCAN_MESSAGES:]
    # Newest first: the new user message, then history from newest to oldest.
    sources = [new_message or ""] + list(reversed(recent))
    haystacks = [s.casefold() for s in sources]
    # Longer names first so "Annina Gisler" is ranked before a shorter, less specific entry;
    # on equal length the thread's own entries come before global ones.
    entries.sort(key=lambda e: (-len(e.name), e.thread_id is None))
    terms = {e.id: _lore_terms(e) for e in entries}

    ordered: list[models.LoreEntry] = []
    seen: set[int] = set()
    loc = " ".join((location or "").split()).casefold()
    if loc:
        for entry in entries:
            aliases = {" ".join(k.split()).casefold() for k in entry.keyword_list}
            if " ".join(entry.name.split()).casefold() == loc or loc in aliases:
                ordered.append(entry)
                seen.add(entry.id)
                break
    for haystack in haystacks:
        for entry in entries:
            if entry.id not in seen and _mentions(haystack, terms[entry.id]):
                ordered.append(entry)
                seen.add(entry.id)

    selected: list[models.LoreEntry] = []
    used = 0
    for entry in ordered:
        if len(selected) >= MAX_LORE_ENTRIES:
            break
        line = format_lore_line(entry.name, entry.category, entry.context_desc)
        if used + len(line) > MAX_LORE_CHARS:
            continue  # skip oversize entries but let shorter, lower-priority ones fit
        selected.append(entry)
        used += len(line) + 1
    return selected


# --- Party state for the chat turn -------------------------------------------

def format_party_line(member: models.PartyMember) -> str:
    """One party member line for the system prompt."""
    kind = " ".join(p.strip() for p in (member.race, member.char_class) if p and p.strip())
    parts = [f"- **{member.name.strip()}**" + (f" ({kind})" if kind else ""),
             f"Level {member.level}, HP {member.hp_current}/{member.hp_max}, AC {member.ac}"]
    for label, text in (("Personality", member.personality), ("Backstory", member.backstory),
                        ("Secrets/goals", member.secrets_or_goals)):
        text = " ".join((text or "").split())
        if text:
            parts.append(f"{label}: {text}")
    return " | ".join(parts)


def _party_name_key(name: str) -> str:
    return " ".join(name.split()).casefold()


async def _apply_party_updates(thread_id: int, updates: list[dict]) -> None:
    """Apply parsed PARTY tags to the active members, keeping HP between 0 and hp_max."""
    if not updates:
        return
    members = {_party_name_key(m.name): m for m in await models.list_party_members(thread_id)}
    for update in updates:
        key = _party_name_key(update["name"])
        member = members.get(key)
        if not member:
            logger.warning("Thread %s: PARTY tag for unknown member %r ignored", thread_id, update["name"])
            continue
        hp = min(max(member.hp_current + update["hp_delta"], 0), member.hp_max)
        members[key] = await models.update_party_member(member.id, hp_current=hp)


async def _run_turn(user: models.User, thread: models.Thread, content: str,
                    replace: tuple[models.Message, models.Message] | None = None):
    """Generate a reply to `content` and persist the exchange.

    With `replace` (the latest user/assistant pair), the reply is generated as if that turn
    never happened: its messages are excluded from history and the pre-turn status/ledger/party
    snapshot (when one was recorded) is used. Only after the model succeeds is the old turn
    rewound and the new one stored, so a failed request never loses the existing reply.
    """
    snapshot = await models.get_turn_snapshot(replace[1].id) if replace else None
    base = snapshot["status"] if snapshot else thread.status()
    base_time = base.get("time") or None
    excluded = {m.id for m in replace} if replace else set()

    settings = await models.get_all_settings()
    history_limit = int(settings.get("llm_history_limit") or 40)
    history = await models.list_messages(thread.id, limit=history_limit + len(excluded))
    history = [m for m in history if m.id not in excluded][-history_limit:]
    try:
        lore = await _match_lore_for_chat(content, history, base.get("location") or None, thread.id)
    except Exception:  # lore is an enhancement; never block a turn on it
        logger.exception("Codex lore matching failed for thread %s", thread.id)
        lore = []
    if lore:
        logger.info("Injecting %d Codex entr(ies) into thread %s: %s", len(lore), thread.id,
                    ", ".join(e.name for e in lore))
    is_party = thread.mode == "party_rpg"
    # On a regenerate/edit, this is the state from before the turn being replaced.
    state = (await campaign.load_state(thread.id, snapshot.get("campaign") if snapshot else None)
             if is_party else None)
    party = [m for m in state.members if m.is_active] if state else []
    if snapshot:  # describe the party as it was before the turn being replaced
        pre_hp = {p["id"]: p["hp_current"] for p in snapshot.get("party", [])}
        for member in party:
            member.hp_current = min(pre_hp.get(member.id, member.hp_current), member.hp_max)
    prompt = build_system_prompt(settings.get("system_prompt"), base.get("location") or None,
                                 base_time, base.get("weather") or None,
                                 [format_lore_line(e.name, e.category, e.context_desc) for e in lore],
                                 mode=thread.mode, party_lines=[format_party_line(m) for m in party],
                                 campaign_state=campaign.format_state(state) if state else "")
    # Send raw assistant content so the model sees its own previous STATUS tags.
    llm_messages = [{"role": "system", "content": prompt}]
    llm_messages += [{"role": m.role, "content": m.raw_content or m.content}
                     for m in history if m.role in ("user", "assistant")]
    llm_messages.append({"role": "user", "content": content})
    accounts = ledger.snapshot_accounts(thread.id, snapshot) if snapshot else None
    llm_messages = await llm.inject_financial_context(llm_messages, thread.id, base_time, accounts)

    try:
        raw, parsed = await llm.generate_reply(llm_messages)
    except llm.LLMError as exc:
        # Nothing is persisted (or rewound) on failure, so the user can simply retry.
        return _json_error(str(exc), 502)
    party_updates: list[dict] = []
    roll_requests: list[dict] = []
    campaign_ops: list[dict] = []
    campaign_events: list[dict] = []
    if is_party:
        parsed.text, party_updates, roll_requests = rpg.parse_rpg_tags(parsed.text)
        parsed.text, campaign_ops = campaign_tags.parse_campaign_tags(parsed.text)
        if not parsed.text:
            return _json_error("The model replied with only hidden tags. Please try again.", 502)

    if replace:
        images.delete_image_files(await models.rewind_turn(thread.id, sorted(excluded), snapshot))
        thread = await models.get_thread(thread.id, user.id)
    # Record the pre-turn state so this turn can be undone by a later regenerate/edit.
    pre_turn = {"status": thread.status(), **await ledger.capture_snapshot(thread.id),
                "party": [{"id": m.id, "hp_current": m.hp_current}
                          for m in await models.list_party_members(thread.id, active_only=False)]}
    user_msg, reply_msg = await models.add_exchange(thread.id, content, parsed.text, raw)
    await models.save_turn_snapshot(reply_msg.id, thread.id, pre_turn)
    await models.update_thread_status(thread.id, parsed.status)
    # Ledger: accrue yield/cashflow for elapsed in-game time first (on pre-existing balances),
    # then apply this turn's LEDGER tags dated at the new in-game time.
    new_time = parsed.status.get("time") or thread.current_time
    try:
        await ledger.apply_time_delta(thread.id, thread.current_time, new_time)
        await ledger.apply_ledger_ops(thread.id, ledger.parse_ledger_tags(raw), new_time)
    except Exception:  # never lose the exchange over a ledger failure
        logger.exception("Ledger update failed for thread %s", thread.id)
    try:
        await _apply_party_updates(thread.id, party_updates)
    except Exception:  # never lose the exchange over a party failure
        logger.exception("Party update failed for thread %s", thread.id)
    try:  # after the HP changes, so damage is taken before a level-up raises max HP
        campaign_events = await campaign.apply_ops(thread.id, reply_msg.id, campaign_ops, new_time)
    except Exception:  # never lose the exchange over a campaign failure
        logger.exception("Campaign update failed for thread %s", thread.id)
    updated = await models.get_thread(thread.id, user.id)
    location_entry = await models.find_lore_entry_by_name(updated.current_location, thread_id=thread.id)
    return {"user_message": user_msg.to_dict(), "assistant_message": reply_msg.to_dict(),
            "status": updated.status(), "status_updated": bool(parsed.status),
            "roll_requests": roll_requests, "campaign_events": campaign_events,
            "location_entry": ({"id": location_entry.id, "name": location_entry.name}
                               if location_entry else None)}


async def _latest_turn(request: Request, thread_id: int, message_id: int):
    """Resolve (user, thread, (user_msg, assistant_msg)) or a JSON error response."""
    user = await auth.get_current_user(request)
    if not user:
        return _json_error("Not authenticated.", 401)
    thread = await models.get_thread(thread_id, user.id)
    if not thread:
        return _json_error("Thread not found.", 404)
    pair = await models.get_last_exchange(thread.id)
    if not pair[0] or message_id not in (pair[0].id, pair[1].id):
        return _json_error("Only the latest exchange can be changed. Reload the page and try again.", 409)
    return user, thread, pair


@app.post("/api/threads/{thread_id}/messages/{message_id}/regenerate")
async def api_regenerate_message(thread_id: int, message_id: int, request: Request):
    """Replace the latest assistant reply with a fresh one, undoing that turn's status/ledger changes."""
    resolved = await _latest_turn(request, thread_id, message_id)
    if isinstance(resolved, Response):
        return resolved
    user, thread, pair = resolved
    if message_id != pair[1].id:
        return _json_error("Only the latest narrator reply can be regenerated.", 409)
    logger.info("Thread %s: regenerating reply %s", thread.id, message_id)
    return await _run_turn(user, thread, pair[0].content, replace=pair)


@app.put("/api/threads/{thread_id}/messages/{message_id}")
async def api_edit_message(thread_id: int, message_id: int, request: Request):
    """Edit the latest user message and re-run the turn with the new text."""
    resolved = await _latest_turn(request, thread_id, message_id)
    if isinstance(resolved, Response):
        return resolved
    user, thread, pair = resolved
    if message_id != pair[0].id:
        return _json_error("Only your latest message can be edited.", 409)
    try:
        body = await request.json()
    except ValueError:
        return _json_error("Invalid JSON body.", 400)
    content = str((body or {}).get("content", "")).strip()
    if not content:
        return _json_error("Message cannot be empty.", 400)
    if len(content) > MAX_MESSAGE_LENGTH:
        return _json_error(f"Message is too long (max {MAX_MESSAGE_LENGTH} characters).", 400)
    logger.info("Thread %s: editing message %s", thread.id, message_id)
    return await _run_turn(user, thread, content, replace=pair)


# --- Party RPG API (JSON) ----------------------------------------------------

PARTY_TEXT_LIMITS = {"name": 120, "role": 40, "char_class": 80, "race": 80, "personality": 1000,
                     "backstory": 2000, "secrets_or_goals": 1000, "appearance_tags": 500}
PARTY_INT_LIMITS = {"level": (1, 100), "hp_max": (1, 9999), "hp_current": (0, 9999), "ac": (0, 100)}
ABILITIES = ("str", "dex", "con", "int", "wis", "cha")
ABILITY_LIMITS = (1, 30)
DC_LIMITS = (0, 100)
MODIFIER_LIMITS = (-100, 100)
ID_LIMITS = (0, 2**63 - 1)  # SQLite INTEGER range


def _clamped_int(label: str, value: object, limits: tuple[int, int]) -> int:
    """Whole number clamped to `limits`; raises a user-presentable ValueError on anything else."""
    try:
        return min(max(int(value), limits[0]), limits[1])
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{label} must be a whole number.") from None


def _party_fields(body: dict) -> dict:
    """Validated party_members columns for the keys present in `body`; raises ValueError."""
    fields: dict = {}
    for key, limit in PARTY_TEXT_LIMITS.items():
        if key in body:
            fields[key] = str(body[key] or "").strip()[:limit] or None
    if "name" in fields and not fields["name"]:
        raise ValueError("Name is required.")
    if "role" in fields:
        fields["role"] = fields["role"] or "companion"
    for key, limits in PARTY_INT_LIMITS.items():
        if key in body:
            fields[key] = _clamped_int(key, body[key], limits)
    if "attributes" in body:
        if not isinstance(body["attributes"], dict):
            raise ValueError("attributes must be an object.")
        fields["attributes_json"] = json.dumps({k: _clamped_int(k, body["attributes"][k], ABILITY_LIMITS)
                                                for k in ABILITIES if k in body["attributes"]})
    if "is_active" in body:
        if not isinstance(body["is_active"], bool):
            raise ValueError("is_active must be true or false.")
        fields["is_active"] = body["is_active"]
    if "lore_entry_id" in body:
        entry_id = body["lore_entry_id"]
        fields["lore_entry_id"] = None if entry_id is None else _clamped_int("lore_entry_id", entry_id, ID_LIMITS)
    return fields


SILVER_LIMITS = (0, campaign_tags.MAX_SILVER)
QTY_LIMITS = (1, campaign_tags.MAX_QTY)
MAX_STARTING_ITEMS = 50


def _one_of(label: str, value: object, allowed: tuple[str, ...]) -> str:
    if value not in allowed:
        raise ValueError(f"{label} must be one of: {', '.join(allowed)}.")
    return value


def _item_fields(body: dict) -> dict:
    """Validated inventory_items columns (except owner_id) for the keys in `body`; raises ValueError."""
    fields: dict = {}
    if "name" in body:
        fields["name"] = " ".join(str(body["name"] or "").split())[:campaign_tags.MAX_NAME_LENGTH]
        if not fields["name"]:
            raise ValueError("Item name is required.")
    if "category" in body:
        fields["category"] = _one_of("category", body["category"], campaign_tags.ITEM_CATEGORIES)
    if "qty" in body:
        fields["qty"] = _clamped_int("qty", body["qty"], QTY_LIMITS)
    if "equipped" in body:
        if not isinstance(body["equipped"], bool):
            raise ValueError("equipped must be true or false.")
        fields["equipped"] = body["equipped"]
    if "notes" in body:
        fields["notes"] = str(body["notes"] or "").strip()[:campaign_tags.MAX_NOTES_LENGTH]
    return fields


def _starting_gear(body: dict) -> tuple[list[dict], int]:
    """Validated (starting_items, starting_silver) of a new party member; raises ValueError."""
    raw = body.get("starting_items") or []
    if not isinstance(raw, list) or not all(isinstance(i, dict) for i in raw):
        raise ValueError("starting_items must be a list of items.")
    if len(raw) > MAX_STARTING_ITEMS:
        raise ValueError(f"A character can start with at most {MAX_STARTING_ITEMS} items.")
    items = [_item_fields(i) for i in raw]
    if any("name" not in i for i in items):
        raise ValueError("Item name is required.")
    return items, _clamped_int("starting_silver", body.get("starting_silver") or 0, SILVER_LIMITS)


def _party_member_dict(member: models.PartyMember) -> dict:
    """JSON view of a member, with the ability scores as an object instead of a JSON string."""
    data = dataclasses.asdict(member)
    try:
        data["attributes"] = json.loads(data.pop("attributes_json") or "{}")
    except ValueError:
        data["attributes"] = {}
    return data


async def _json_object(request: Request) -> dict:
    """The request body as a JSON object; raises ValueError."""
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        raise ValueError("Invalid JSON body.")
    return body


async def _owned_party_member(request: Request, member_id: int):
    """Resolve (user, member) or a JSON error response."""
    user = await auth.get_current_user(request)
    if not user:
        return _json_error("Not authenticated.", 401)
    member = await models.get_party_member(member_id)
    if not member or not await models.get_thread(member.thread_id, user.id):
        return _json_error("Party member not found.", 404)
    return user, member


@app.get("/api/threads/{thread_id}/party")
async def api_list_party(thread_id: int, request: Request):
    """Every party member of the thread, including inactive ones (see is_active)."""
    user = await auth.get_current_user(request)
    if not user:
        return _json_error("Not authenticated.", 401)
    thread = await models.get_thread(thread_id, user.id)
    if not thread:
        return _json_error("Thread not found.", 404)
    members = await models.list_party_members(thread.id, active_only=False)
    return {"members": [_party_member_dict(m) for m in members], "silver": thread.silver}


@app.post("/api/threads/{thread_id}/party")
async def api_create_party_member(thread_id: int, request: Request):
    user = await auth.get_current_user(request)
    if not user:
        return _json_error("Not authenticated.", 401)
    thread = await models.get_thread(thread_id, user.id)
    if not thread:
        return _json_error("Thread not found.", 404)
    try:
        body = await _json_object(request)
        fields = _party_fields(body)
        items, silver = _starting_gear(body)
    except ValueError as exc:
        return _json_error(str(exc), 400)
    if "name" not in fields:
        return _json_error("Name is required.", 400)
    if fields.get("lore_entry_id") is not None and not await models.get_lore_entry(fields["lore_entry_id"]):
        return _json_error("Codex entry not found.", 400)
    hp_max = fields.setdefault("hp_max", 10)
    fields["hp_current"] = min(fields.get("hp_current", hp_max), hp_max)  # new members start at full HP
    member = await models.create_party_member(thread.id, **fields)
    if member.level > 1:
        member = await models.update_party_member(member.id, **campaign.level_fields(member.level))
    await campaign.add_starting_gear(thread.id, member.id, items, silver)
    logger.info("Thread %s: party member %s created by '%s'", thread.id, member.id, user.username)
    return _party_member_dict(member)


@app.put("/api/party/{member_id}")
async def api_update_party_member(member_id: int, request: Request):
    """Update the given fields; omitted fields keep their stored values."""
    resolved = await _owned_party_member(request, member_id)
    if isinstance(resolved, Response):
        return resolved
    user, member = resolved
    try:
        fields = _party_fields(await _json_object(request))
    except ValueError as exc:
        return _json_error(str(exc), 400)
    if fields.get("lore_entry_id") is not None and not await models.get_lore_entry(fields["lore_entry_id"]):
        return _json_error("Codex entry not found.", 400)
    if "hp_current" in fields or "hp_max" in fields:
        fields["hp_current"] = min(fields.get("hp_current", member.hp_current), fields.get("hp_max", member.hp_max))
    if fields.get("level", member.level) != member.level:
        fields.update(campaign.level_fields(fields["level"]))
    member = await models.update_party_member(member.id, **fields)
    logger.info("Party member %s updated by '%s'", member_id, user.username)
    return _party_member_dict(member)


@app.delete("/api/party/{member_id}")
async def api_delete_party_member(member_id: int, request: Request):
    resolved = await _owned_party_member(request, member_id)
    if isinstance(resolved, Response):
        return resolved
    user, member = resolved
    await models.delete_party_member(member.id)
    logger.info("Party member %s deleted by '%s'", member_id, user.username)
    return {"deleted": member_id}


# --- Inventory and journal API (JSON) ------------------------------------------

async def _owned_thread(request: Request, thread_id: int):
    """The user's thread or a JSON error response."""
    user = await auth.get_current_user(request)
    if not user:
        return _json_error("Not authenticated.", 401)
    return await models.get_thread(thread_id, user.id) or _json_error("Thread not found.", 404)


async def _item_owner(body: dict, story_id: int) -> Optional[int]:
    """The validated owner_id in `body` (None = party stash); raises ValueError."""
    if body.get("owner_id") is None:
        return None
    member = await models.get_party_member(_clamped_int("owner_id", body["owner_id"], ID_LIMITS))
    if not member or member.thread_id != story_id:
        raise ValueError("Party member not found.")
    return member.id


@app.get("/api/threads/{thread_id}/inventory")
async def api_list_inventory(thread_id: int, request: Request):
    thread = await _owned_thread(request, thread_id)
    if isinstance(thread, Response):
        return thread
    state = await campaign.load_state(thread.id)
    return {"silver": state.silver, "items": state.items,
            "members": [{"id": m.id, "name": m.name, "is_active": m.is_active} for m in state.members]}


@app.post("/api/threads/{thread_id}/inventory")
async def api_create_item(thread_id: int, request: Request):
    """Add an item; the same item with the same owner is stacked."""
    thread = await _owned_thread(request, thread_id)
    if isinstance(thread, Response):
        return thread
    try:
        body = await _json_object(request)
        fields = _item_fields(body)
        owner_id = await _item_owner(body, thread.id)
        if "name" not in fields:
            raise ValueError("Item name is required.")
    except ValueError as exc:
        return _json_error(str(exc), 400)
    if owner_id is None:
        fields["equipped"] = False
    return await campaign.create_item(thread.id, owner_id, fields)


@app.put("/api/threads/{thread_id}/silver")
async def api_set_silver(thread_id: int, request: Request):
    thread = await _owned_thread(request, thread_id)
    if isinstance(thread, Response):
        return thread
    try:
        silver = _clamped_int("silver", (await _json_object(request)).get("silver"), SILVER_LIMITS)
    except ValueError as exc:
        return _json_error(str(exc), 400)
    await campaign.set_silver(thread.id, silver)
    return {"silver": silver}


@app.put("/api/inventory/{item_id}")
async def api_update_item(item_id: int, request: Request):
    """Update the given fields; an item moved to the party stash is unequipped."""
    item = await campaign.get_item(item_id)
    thread = await _owned_thread(request, item["story_id"] if item else 0)
    if isinstance(thread, Response):
        return thread
    try:
        body = await _json_object(request)
        fields = _item_fields(body)
        if "owner_id" in body:
            fields["owner_id"] = await _item_owner(body, thread.id)
    except ValueError as exc:
        return _json_error(str(exc), 400)
    if fields.get("owner_id", item["owner_id"]) is None:
        fields["equipped"] = False
    return await campaign.update_item(item_id, **fields)


@app.delete("/api/inventory/{item_id}")
async def api_delete_item(item_id: int, request: Request):
    item = await campaign.get_item(item_id)
    thread = await _owned_thread(request, item["story_id"] if item else 0)
    if isinstance(thread, Response):
        return thread
    await campaign.delete_item(item_id)
    return {"deleted": item_id}


def _clue_fields(body: dict) -> dict:
    """Validated clues columns for the keys present in `body`; raises ValueError."""
    fields: dict = {}
    if "title" in body:
        fields["title"] = " ".join(str(body["title"] or "").split())[:campaign_tags.MAX_TITLE_LENGTH]
        if not fields["title"]:
            raise ValueError("Title is required.")
    if "type" in body:
        fields["type"] = _one_of("type", body["type"], campaign_tags.CLUE_TYPES)
    if "content" in body:
        fields["content"] = str(body["content"] or "").strip()[:campaign_tags.MAX_CONTENT_LENGTH]
    return fields


@app.get("/api/threads/{thread_id}/clues")
async def api_list_clues(thread_id: int, request: Request):
    thread = await _owned_thread(request, thread_id)
    if isinstance(thread, Response):
        return thread
    return {"clues": (await campaign.load_state(thread.id)).clues}


@app.post("/api/threads/{thread_id}/clues")
async def api_create_clue(thread_id: int, request: Request):
    thread = await _owned_thread(request, thread_id)
    if isinstance(thread, Response):
        return thread
    try:
        fields = _clue_fields(await _json_object(request))
        if "title" not in fields:
            raise ValueError("Title is required.")
    except ValueError as exc:
        return _json_error(str(exc), 400)
    return await campaign.create_clue(thread.id, discovered_at=thread.current_time, **fields)


@app.put("/api/clues/{clue_id}")
async def api_update_clue(clue_id: int, request: Request):
    clue = await campaign.get_clue(clue_id)
    thread = await _owned_thread(request, clue["story_id"] if clue else 0)
    if isinstance(thread, Response):
        return thread
    try:
        fields = _clue_fields(await _json_object(request))
    except ValueError as exc:
        return _json_error(str(exc), 400)
    return await campaign.update_clue(clue_id, **fields)


@app.delete("/api/clues/{clue_id}")
async def api_delete_clue(clue_id: int, request: Request):
    clue = await campaign.get_clue(clue_id)
    thread = await _owned_thread(request, clue["story_id"] if clue else 0)
    if isinstance(thread, Response):
        return thread
    await campaign.delete_clue(clue_id)
    return {"deleted": clue_id}


@app.post("/api/rpg/roll")
async def api_rpg_roll(request: Request):
    """Roll a d20 for a thread the user owns.

    With `dc`, an ability check is rolled using `attr_score` (default 10); otherwise a plain
    d20 with `modifier` (default 0).
    """
    user = await auth.get_current_user(request)
    if not user:
        return _json_error("Not authenticated.", 401)
    try:
        body = await _json_object(request)
        thread_id = _clamped_int("thread_id", body.get("thread_id"), ID_LIMITS)
        dc = None if body.get("dc") is None else _clamped_int("dc", body["dc"], DC_LIMITS)
        attr_score = _clamped_int("attr_score", body.get("attr_score", rpg.DEFAULT_ABILITY_SCORE), ABILITY_LIMITS)
        modifier = _clamped_int("modifier", body.get("modifier", 0), MODIFIER_LIMITS)
    except ValueError as exc:
        return _json_error(str(exc), 400)
    if not await models.get_thread(thread_id, user.id):
        return _json_error("Thread not found.", 404)
    advantage, disadvantage = body.get("advantage") is True, body.get("disadvantage") is True
    if dc is None:
        return rpg.roll_d20(modifier, advantage, disadvantage)
    return rpg.roll_check(attr_score, dc, advantage, disadvantage)


# --- World creator (party_rpg mode) --------------------------------------------

# Per scale: (min, max) places and factions (None = no upper limit), what the map covers, and the
# least max_tokens that fits the JSON (the chat setting is usually too low for it).
WORLD_SCALES = {
    "small": {"locations": (3, 4), "factions": (1, 2), "max_tokens": 2000,
              "area": "a small local area, such as one valley or island"},
    "medium": {"locations": (6, 8), "factions": (3, 3), "max_tokens": 3000,
               "area": "a region with varied terrain"},
    "large": {"locations": (10, 14), "factions": (4, 5), "max_tokens": 5000,
              "area": "a whole continent with several realms"},
    "gargantuan": {"locations": (18, 25), "factions": (6, None), "max_tokens": 8000,
                   "area": "a vast world with several continents and seas"},
}
WORLD_TEXT_LIMITS = {"name": 120, "tone": 120, "pitch": 1000}
MAX_WORLD_SUMMARY_LENGTH = 3000
MAP_STYLE = "top-down parchment fantasy map, ink and watercolor style, no text, no labels"


def _count_range(limits: tuple[int, Optional[int]]) -> str:
    low, high = limits
    if high is None:
        return f"at least {low}"
    return str(low) if low == high else f"{low} to {high}"


def _world_messages(name: str, scale: str, tone: str, pitch: str) -> list[dict]:
    spec = WORLD_SCALES[scale]
    system = f"""You design fantasy worlds for a tabletop role-playing game.
Return ONLY one valid JSON object, without Markdown or commentary, in exactly this shape:
{{"summary": "...", "map_prompt": "...",
 "locations": [{{"name": "...", "short_desc": "...", "x": 0, "y": 0, "keywords": ["..."]}}],
 "factions": [{{"name": "...", "short_desc": "...", "keywords": ["..."]}}]}}

- summary: one or two short paragraphs about the world.
- map_prompt: an English image prompt that starts with "{MAP_STYLE}" and shows {spec['area']}. \
Describe the terrain and where it lies, so that it fits the coordinates of the locations.
- locations: {_count_range(spec['locations'])} unique places. x and y are numbers from 0 to 100, in percent \
from the left and top edge of the map. Spread the places out and keep them away from the edges.
- factions: {_count_range(spec['factions'])} unique factions.
- short_desc: one or two sentences. keywords: up to 4 aliases or related names.
- Write everything except map_prompt in the language of the pitch."""
    lines = [f"World name: {name}", f"Scale: {scale}", f"Tone: {tone or 'your choice'}",
             f"Pitch: {pitch or 'your choice'}"]
    return [{"role": "system", "content": system}, {"role": "user", "content": "\n".join(lines)}]


def _percent(value: object) -> float:
    """Map coordinate clamped to 0-100; anything that is not a number ends up in the middle."""
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return 50.0
    return round(min(max(number, 0.0), 100.0), 2) if number == number else 50.0  # NaN != NaN


def _world_items(value: object, limit: Optional[int]) -> list[dict]:
    """Clean generated locations/factions: named, unique, length-limited, and at most `limit`."""
    items: dict[str, dict] = {}
    for raw in value if isinstance(value, list) else []:
        if not isinstance(raw, dict):
            continue
        name = " ".join(str(raw.get("name") or "").split())[:120]
        if not name or name.casefold() in items:
            continue
        keywords = raw.get("keywords")
        if isinstance(keywords, list):
            keywords = ",".join(str(k) for k in keywords)
        items[name.casefold()] = {"name": name, "short_desc": str(raw.get("short_desc") or "").strip()[:500],
                                  "keywords": _normalize_keywords(keywords),
                                  "x": _percent(raw.get("x")), "y": _percent(raw.get("y"))}
    return list(items.values())[:limit]


def _parse_world(raw: str, scale: str) -> dict:
    """Parse the model's JSON, tolerating a code fence or text around it; raises ValueError."""
    try:
        data = json.loads(raw[raw.find("{"):raw.rfind("}") + 1])
    except (ValueError, RecursionError):
        raise ValueError("The model did not return valid JSON. Please try again.") from None
    spec = WORLD_SCALES[scale]
    locations = _world_items(data.get("locations"), spec["locations"][1])
    if not locations:
        raise ValueError("The model returned a world without any places. Please try again.")
    map_prompt = str(data.get("map_prompt") or "").strip()
    if MAP_STYLE not in map_prompt:  # the style is required, whatever the model wrote
        map_prompt = images.build_prompt(map_prompt or spec["area"], MAP_STYLE)
    return {"summary": str(data.get("summary") or "").strip()[:MAX_WORLD_SUMMARY_LENGTH],
            "map_prompt": map_prompt[:images.MAX_PROMPT_LENGTH], "locations": locations,
            "factions": _world_items(data.get("factions"), spec["factions"][1])}


async def _save_world_lore(category: str, items: list[dict], thread_id: int) -> list[models.LoreEntry]:
    """Store generated items in the thread's Codex; its existing entry with the same name is reused unchanged."""
    entries = []
    for item in items:
        entry = await models.find_lore_entry_by_name(item["name"], category, thread_id, include_global=False)
        entries.append(entry or await models.create_lore_entry(category, item["name"], item["short_desc"], "",
                                                               item["keywords"], thread_id=thread_id))
    return entries


async def _world_dict(world: models.WorldMap) -> dict:
    """JSON view of a world, with the pins as a list that follows later edits in the Codex."""
    data = dataclasses.asdict(world)
    pins = json.loads(data.pop("pins_json") or "[]")
    entries = {e.id: e for e in await models.list_lore_entries()}
    for pin in pins:
        entry = entries.get(pin["lore_entry_id"])
        if entry:
            pin["name"], pin["short_desc"] = entry.name, entry.short_desc or pin["short_desc"]
        else:  # deleted from the Codex: keep the pin with its original text
            pin["lore_entry_id"] = None
    return {**data, "image_url": world.image_url, "pins": pins}


@app.get("/api/threads/{thread_id}/world")
async def api_get_world(thread_id: int, request: Request):
    """The thread's saved world, or null if none has been generated yet."""
    user = await auth.get_current_user(request)
    if not user:
        return _json_error("Not authenticated.", 401)
    thread = await models.get_thread(thread_id, user.id)
    if not thread:
        return _json_error("Thread not found.", 404)
    world = await models.get_world_map(thread.id)
    return {"world": await _world_dict(world) if world else None}


@app.post("/api/threads/{thread_id}/world/generate")
async def api_generate_world(thread_id: int, request: Request):
    """Generate a world, add its places and factions to the Codex, and save it with a map image.

    The world is saved before the image is generated, so an image failure only gives a warning.
    """
    user = await auth.get_current_user(request)
    if not user:
        return _json_error("Not authenticated.", 401)
    thread = await models.get_thread(thread_id, user.id)
    if not thread:
        return _json_error("Thread not found.", 404)
    if thread.mode != "party_rpg":
        return _json_error("Only Party RPG stories can have a world.", 400)
    try:
        body = await _json_object(request)
    except ValueError as exc:
        return _json_error(str(exc), 400)
    name, tone, pitch = (str(body.get(key) or "").strip()[:limit] for key, limit in WORLD_TEXT_LIMITS.items())
    scale = str(body.get("scale") or "medium")
    if not name:
        return _json_error("Name is required.", 400)
    if scale not in WORLD_SCALES:
        return _json_error(f"Scale must be one of: {', '.join(WORLD_SCALES)}.", 400)

    config = await llm.load_config()
    config.max_tokens = max(config.max_tokens, WORLD_SCALES[scale]["max_tokens"])
    try:
        generated = _parse_world(await llm.chat_completion(_world_messages(name, scale, tone, pitch), config), scale)
    except (llm.LLMError, ValueError) as exc:
        return _json_error(str(exc), 502)

    entries = await _save_world_lore("location", generated["locations"], thread.id)
    await _save_world_lore("faction", generated["factions"], thread.id)
    pins = [{"name": loc["name"], "short_desc": loc["short_desc"], "x": loc["x"], "y": loc["y"],
             "lore_entry_id": entry.id} for loc, entry in zip(generated["locations"], entries)]
    fields = {"name": name, "scale": scale, "tone": tone, "pitch": pitch, "summary": generated["summary"],
              "map_prompt": generated["map_prompt"], "pins_json": json.dumps(pins)}
    previous = await models.get_world_map(thread.id)
    world = await models.upsert_world_map(thread.id, **fields)
    if previous and previous.image_path:
        images.delete_image_files([previous.image_path])

    warning = None
    image_config = await images.load_config()
    if not _images_configured(image_config):
        warning = "The world was saved without a map image, because image generation is not configured."
    else:
        try:
            rel_path = await images.generate_image(world.map_prompt, thread.id, image_config, prefix=images.MAP_PREFIX)
            world = await models.upsert_world_map(thread.id, **fields, image_path=rel_path)
        except images.ImageError as exc:
            warning = f"The world was saved without a map image. {exc}"
        except Exception:  # never lose the world over an image failure
            logger.exception("Map image failed for thread %s", thread.id)
            warning = "The world was saved, but the map image could not be created."
    logger.info("Thread %s: %s world with %d places generated by '%s'", thread.id, scale, len(pins), user.username)
    return {"world": await _world_dict(world), "warning": warning}


# --- Scene illustration -------------------------------------------------------

SCENE_TEXT_LENGTH = 600
MAX_SCENE_ENTRIES = 4
_MARKDOWN_RE = re.compile(r"[*_`#>]+|-{3,}")


def _scene_summary(text: str) -> str:
    """Plain-text, length-limited version of the narration for the image prompt."""
    plain = " ".join(_MARKDOWN_RE.sub(" ", text or "").split())
    if len(plain) <= SCENE_TEXT_LENGTH:
        return plain
    cut = plain[:SCENE_TEXT_LENGTH]
    return cut[:cut.rfind(" ")] if " " in cut else cut


async def _match_codex_entries(text: str, location: Optional[str], thread_id: int) -> list[models.LoreEntry]:
    """The thread's own and global entries whose name appears (as a whole word, case-insensitively) in the text.

    The thread's current location is always considered first, so the setting stays consistent
    even when the narration does not name it. Longer names win (e.g. "Old Mill" before "Mill").
    """
    haystack = (text or "").casefold()
    matched: list[models.LoreEntry] = []
    loc_entry = await models.find_lore_entry_by_name(location, thread_id=thread_id)
    if loc_entry:
        matched.append(loc_entry)
    entries = sorted(await models.list_lore_entries(thread_id=thread_id, include_global=True),
                     key=lambda e: (-len(e.name), e.thread_id is None))
    for entry in entries:
        name = entry.name.strip().casefold()
        if len(name) < 3 or any(e.id == entry.id for e in matched):
            continue
        if re.search(rf"(?<!\w){re.escape(name)}(?!\w)", haystack):
            matched.append(entry)
    return matched[:MAX_SCENE_ENTRIES]


def _scene_prompt(summary: str, entries: list[models.LoreEntry]) -> str:
    anchors = [f"{e.name}: {e.visual_prompt_base.strip()}" for e in entries if (e.visual_prompt_base or "").strip()]
    parts = ["Cinematic illustration of this scene", summary, *anchors]
    return images.build_prompt(None, ". ".join(p for p in parts if p))


@app.post("/api/messages/{msg_id}/illustrate")
async def api_illustrate_message(msg_id: int, request: Request):
    """Generate a scene image for a narrator reply and attach it to the message."""
    user = await auth.get_current_user(request)
    if not user:
        return _json_error("Not authenticated.", 401)
    message = await models.get_message_for_user(msg_id, user.id)
    if not message:
        return _json_error("Message not found.", 404)
    if message.role != "assistant":
        return _json_error("Only narrator replies can be illustrated.", 400)
    config = await images.load_config()
    if not _images_configured(config):
        return _json_error("Image generation is not configured. Set it up in Settings.", 400)

    thread = await models.get_thread(message.thread_id, user.id)
    entries = await _match_codex_entries(message.content, thread.current_location if thread else None,
                                         message.thread_id)
    prompt = _scene_prompt(_scene_summary(message.content), entries)
    if not prompt:
        return _json_error("There is nothing in this reply to illustrate.", 400)
    try:
        rel_path = await images.generate_image(prompt, message.thread_id, config, prefix=images.SCENE_PREFIX)
    except images.ImageError as exc:
        return _json_error(str(exc), 502)

    if not await models.get_message_for_user(msg_id, user.id):  # deleted (regenerated) meanwhile
        images.delete_image_files([rel_path])
        return _json_error("The message was replaced while the image was generating.", 409)
    previous = await models.set_message_image(msg_id, rel_path)
    if previous and previous != rel_path:
        images.delete_image_files([previous])
    logger.info("Illustrated message %s with %d Codex match(es)", msg_id, len(entries))
    return {"message_id": msg_id, "image_url": f"/static/images/{rel_path}",
            "matched_entries": [{"id": e.id, "name": e.name, "category": e.category} for e in entries]}


# --- Codex (lore gallery) ---------------------------------------------------

MAX_CONTEXT_LENGTH = 500


MAX_KEYWORDS_LENGTH = 500
MAX_LONG_DESC_LENGTH = 3000


def _normalize_keywords(value: object) -> str:
    """Comma-separated, whitespace-collapsed, de-duplicated keyword list."""
    seen: dict[str, str] = {}
    for raw in str(value or "").split(","):
        kw = " ".join(raw.split())[:80]
        if kw and kw.casefold() not in seen:
            seen[kw.casefold()] = kw
    return ", ".join(seen.values())[:MAX_KEYWORDS_LENGTH]


def _normalize_category(value: object) -> str:
    """Lower-case, whitespace-collapsed, length-limited free-text category."""
    return " ".join(str(value or "").split()).lower()[:models.MAX_CATEGORY_LENGTH]


async def _lore_thread(value: object, user: models.User):
    """Resolve an optional thread_id to the user's thread (None if not given) or a JSON error response."""
    if value is None or value == "":
        return None
    try:
        thread_id = _clamped_int("thread_id", value, ID_LIMITS)
    except ValueError as exc:
        return _json_error(str(exc), 400)
    return await models.get_thread(thread_id, user.id) or _json_error("Thread not found.", 404)


async def _lore_name_taken(name: str, category: str, thread_id: Optional[int],
                           entry_id: Optional[int] = None) -> bool:
    """True if another entry in the same scope (that thread, or the global entries) has this name."""
    entries = await models.list_lore_entries(category, thread_id, include_global=False)
    return any(e.thread_id == thread_id and e.id != entry_id and e.name.strip().casefold() == name.casefold()
               for e in entries)


@app.get("/codex", response_class=HTMLResponse)
async def codex_page(request: Request):
    """All Codex entries, or with ?thread_id= only that campaign's entries plus the global ones."""
    user = await auth.get_current_user(request)
    if not user:
        return redirect("/login")
    thread = await _lore_thread(request.query_params.get("thread_id"), user)
    if isinstance(thread, Response):
        return redirect("/codex")
    thread_id = thread.id if thread else None
    present = await models.list_lore_categories(thread_id)
    category = _normalize_category(request.query_params.get("category", "all"))
    if category not in present:
        category = "all"
    entries = await models.list_lore_entries(None if category == "all" else category, thread_id)
    open_entry = request.query_params.get("entry", "")
    image_config = await images.load_config()
    suggestions = sorted(set(present) | set(models.DEFAULT_LORE_CATEGORIES), key=str.casefold)
    return render(request, "codex.html", user=user, settings=await models.get_all_settings(),
                  thread=None, codex_thread=thread, entries=[e.to_dict() for e in entries], tabs=present,
                  category=category, category_suggestions=suggestions,
                  open_entry=int(open_entry) if open_entry.isdigit() else None,
                  images_enabled=_images_configured(image_config))


@app.post("/api/lore")
async def api_create_lore(request: Request):
    user = await auth.get_current_user(request)
    if not user:
        return _json_error("Not authenticated.", 401)
    try:
        body = await request.json() or {}
    except ValueError:
        return _json_error("Invalid JSON body.", 400)
    category = _normalize_category(body.get("category"))
    name = str(body.get("name", "")).strip()[:120]
    if not category:
        return _json_error("Category is required.", 400)
    if not name:
        return _json_error("Name is required.", 400)
    thread = await _lore_thread(body.get("thread_id", request.query_params.get("thread_id")), user)
    if isinstance(thread, Response):
        return thread
    thread_id = thread.id if thread else None
    if await _lore_name_taken(name, category, thread_id):
        return _json_error(f"A {category} named '{name}' already exists.", 409)
    entry = await models.create_lore_entry(
        category, name, str(body.get("short_desc", "")).strip()[:500],
        str(body.get("visual_prompt_base", "")).strip()[:images.MAX_PROMPT_LENGTH],
        _normalize_keywords(body.get("keywords")),
        str(body.get("long_desc") or "").strip()[:MAX_LONG_DESC_LENGTH], thread_id)
    logger.info("Lore entry %s (%s) created by '%s'", entry.id, category, user.username)
    return entry.to_dict()


@app.get("/api/lore/{entry_id}")
async def api_get_lore(entry_id: int, request: Request):
    user = await auth.get_current_user(request)
    if not user:
        return _json_error("Not authenticated.", 401)
    thread = await _lore_thread(request.query_params.get("thread_id"), user)
    if isinstance(thread, Response):
        return thread
    entry = await models.get_lore_entry(entry_id)
    if not entry or (thread and entry.thread_id not in (None, thread.id)):
        return _json_error("Entry not found.", 404)
    return {**entry.to_dict(), "images": [i.to_dict() for i in await models.list_lore_images(entry_id)]}


@app.put("/api/lore/{entry_id}")
async def api_update_lore(entry_id: int, request: Request):
    user = await auth.get_current_user(request)
    if not user:
        return _json_error("Not authenticated.", 401)
    existing = await models.get_lore_entry(entry_id)
    if not existing:
        return _json_error("Entry not found.", 404)
    try:
        body = await request.json() or {}
    except ValueError:
        return _json_error("Invalid JSON body.", 400)
    category = _normalize_category(body.get("category"))
    name = str(body.get("name", "")).strip()[:120]
    if not category:
        return _json_error("Category is required.", 400)
    if not name:
        return _json_error("Name is required.", 400)
    if await _lore_name_taken(name, category, existing.thread_id, entry_id):
        return _json_error(f"A {category} named '{name}' already exists.", 409)
    # Accept both the stored field names and the descriptive aliases.
    short_desc = body.get("short_desc", body.get("short_description", ""))
    visual_prompt = body.get("visual_prompt_base", body.get("base_visual_prompt", ""))
    entry = await models.update_lore_entry(
        entry_id, category, name, str(short_desc or "").strip()[:500],
        str(visual_prompt or "").strip()[:images.MAX_PROMPT_LENGTH],
        # Omitted keywords keep the stored value (older clients); an empty string clears them.
        _normalize_keywords(body["keywords"]) if "keywords" in body else None,
        str(body["long_desc"] or "").strip()[:MAX_LONG_DESC_LENGTH] if "long_desc" in body else None)
    logger.info("Lore entry %s updated by '%s'", entry_id, user.username)
    return entry.to_dict()


@app.delete("/api/lore/{entry_id}")
async def api_delete_lore(entry_id: int, request: Request):
    user = await auth.get_current_user(request)
    if not user:
        return _json_error("Not authenticated.", 401)
    if not await models.get_lore_entry(entry_id):
        return _json_error("Entry not found.", 404)
    images.delete_image_files(await models.delete_lore_entry(entry_id))
    logger.info("Lore entry %s deleted by '%s'", entry_id, user.username)
    return {"deleted": entry_id}


@app.post("/api/lore/{entry_id}/images")
async def api_generate_lore_image(entry_id: int, request: Request):
    user = await auth.get_current_user(request)
    if not user:
        return _json_error("Not authenticated.", 401)
    entry = await models.get_lore_entry(entry_id)
    if not entry:
        return _json_error("Entry not found.", 404)
    try:
        body = await request.json() or {}
    except ValueError:
        body = {}
    context = str(body.get("context", "")).strip()[:MAX_CONTEXT_LENGTH]
    prompt = images.build_prompt(entry.visual_prompt_base, context)
    if not prompt:
        return _json_error("Add a base visual prompt or some context first.", 400)
    try:
        rel_path = await images.generate_image(prompt, entry.id)
    except images.ImageError as exc:
        return _json_error(str(exc), 502)
    image = await models.add_lore_image(entry.id, prompt, rel_path)
    return {"image": image.to_dict(), "entry": (await models.get_lore_entry(entry.id)).to_dict()}


@app.get("/settings", response_class=HTMLResponse)
async def settings_page(request: Request):
    user = await auth.get_current_user(request)
    if not user:
        return redirect("/login")
    return render(request, "settings.html", user=user, settings=await models.get_all_settings(),
                  saved=request.query_params.get("saved") == "1", error=None,
                  default_system_prompt=DEFAULT_SYSTEM_PROMPT)


@app.post("/settings")
async def settings_update(request: Request) -> Response:
    user = await auth.get_current_user(request)
    if not user:
        return redirect("/login")
    form = await request.form()
    provider = str(form.get("llm_provider", "")).strip() or "openrouter"
    base_url = str(form.get("llm_base_url", "")).strip().rstrip("/")
    model = str(form.get("llm_model", "")).strip()
    new_key = str(form.get("llm_api_key", "")).strip()

    if not base_url.startswith(("http://", "https://")) or not model:
        return render(request, "settings.html", status_code=400, user=user, saved=False,
                      settings=await models.get_all_settings(), default_system_prompt=DEFAULT_SYSTEM_PROMPT,
                      error="Base URL must start with http:// or https://, and Model ID is required.")

    updates = {"llm_provider": provider, "llm_base_url": base_url, "llm_model": model}
    # Store an empty value when the prompt equals the default, so future default updates apply.
    system_prompt = str(form.get("system_prompt", "")).replace("\r\n", "\n").strip()
    updates["system_prompt"] = "" if system_prompt == DEFAULT_SYSTEM_PROMPT.strip() else system_prompt
    for key, cast, low, high in (("llm_temperature", float, 0.0, 2.0),
                                 ("llm_max_tokens", int, 64, 8192),
                                 ("llm_history_limit", int, 2, 200)):
        try:
            updates[key] = str(min(max(cast(str(form.get(key, "")).strip()), low), high))
        except ValueError:
            pass  # Keep the stored value on invalid input.
    if form.get("clear_api_key") == "on":
        updates["llm_api_key"] = ""
    elif new_key:  # A blank field keeps the stored key.
        updates["llm_api_key"] = new_key
    reader_font = str(form.get("reader_font", "")).strip().lower()
    if reader_font in ("sans", "serif", "mono"):
        updates["reader_font"] = reader_font
    for key in models.BOOLEAN_SETTINGS:
        updates[key] = "true" if form.get(key) == "on" else "false"

    image_provider = str(form.get("image_provider", "")).strip().lower()
    if image_provider in images.PROVIDERS:
        updates["image_provider"] = image_provider
    updates["image_model"] = str(form.get("image_model", "")).strip() or images.DEFAULT_MODEL
    new_image_key = str(form.get("image_api_key", "")).strip()
    if form.get("clear_image_api_key") == "on":
        updates["image_api_key"] = ""
    elif new_image_key:  # A blank field keeps the stored key.
        updates["image_api_key"] = new_image_key
    updates["comfyui_base_url"] = str(form.get("comfyui_base_url", "")).strip().rstrip("/")
    updates["comfyui_workflow_path"] = str(form.get("comfyui_workflow_path", "")).strip()

    await models.set_settings(updates)
    logger.info("Settings updated by '%s'", user.username)
    return redirect("/settings?saved=1")

