# Architecture

The [roadmap](rpg_engine_v2_architecture_roadmap_for_cline.md) describes all phases.
This file describes what is built: **Phases 0, 1 and 2**.

## Principle

Python and SQLite own rules, state and math. The LLM only narrates and returns JSON that
Python validates and applies. Until the Phase 3 rules engine, the LLM still chooses DCs,
modifiers and damage; Python rolls the d20s.

## Layout

| Path | Responsibility |
|---|---|
| `app/main.py` | App factory, startup, error responses |
| `app/config.py` | Settings from the environment |
| `app/middleware.py` | Body limits, origin check, security headers |
| `app/dependencies.py` | Database connection, session and client IP per request |
| `app/routers/` | HTTP only; calls services |
| `app/services/` | Application logic; no HTTP routing |
| `app/schemas/` | Request, response, manifest, LLM reply and state models |
| `app/db/` | Connections, migrations, campaign registry, settings and paths |
| `templates/`, `static/` | Page shells and plain JavaScript using the API |

Playing a turn uses these services:

| Service | Responsibility |
|---|---|
| `turn_service` | Runs the turn and stores the result |
| `prompt_service` | Builds the prompt; no database or network access |
| `llm_service` | HTTP client for OpenAI-compatible APIs |
| `llm_parser` | Turns the raw reply into messages and state changes |
| `state_service` | Reads state, applies changes and player edits, takes and restores snapshots |
| `settings_service` | Provider settings and API keys |
| `log_service` | Markdown and JSON story logs |

## Data

```text
data/
├── global.db              registry, admin, sessions, settings
├── campaigns/<slug>/      campaign.db and assets/
├── backups/               copies made before migrations
├── trash/                 deleted campaigns with registry.json
└── tmp/                   staging; emptied at startup
```

- `slug` is permanent and names the folder. `display_name` exists only in `global.db`,
  so renaming touches no campaign files.
- Folders are built in `tmp/` and then renamed into place inside the registry
  transaction. `tmp/` must share a filesystem with `campaigns/` and `trash/`.
- Directories are `0700` and databases `0600`. API keys are stored unencrypted in
  `global.db`, protected by those permissions and masked by the API.
- `campaign.db` holds `turns`, `messages`, `campaign_state` (coins, combat, ambience),
  `inventory_items`, `npcs` and `journal_entries`. These tables are `STRICT`.
- Items and NPCs are matched by `name_key`, folded in Python because SQLite's `NOCASE`
  ignores letters such as å, ä and ö.

## Turns

1. Reserve the campaign in memory. Another turn or a delete now gets a 409.
2. Save the turn as `pending` with ten d20 rolls.
3. Call the LLM with no transaction open.
4. Save messages, snapshot and state changes in one transaction, and mark the turn
   `complete`. On any error it becomes `failed` and the state is unchanged.

- The browser chooses `client_turn_id`. Resending a completed one returns the stored
  turn, so changes apply once.
- Retrying a failed turn keeps its dice but gives it a new, latest `id`. Snapshots rely
  on turns completing in `id` order.
- A `pending` turn that nobody is working on was cut off by a crash or an export. It is
  reported as failed and can be retried.
- `turns.state_before` is the full state before the turn, kept for the latest 20.
  `restore_snapshot()` accepts only the latest completed turn. Undo and Regenerate will
  use it; they have no API or buttons yet.
- **Limitation:** restoring a snapshot also discards coins, items and notes the player
  edited after that turn began saving. Undo must handle this or warn about it.

## State and player edits

- `GET /state` returns everything around the story except the journal, which can be long
  and is paged. The page fetches it on load, after each turn and after coin or item edits.
  It is not part of the turn response, so resending a turn still returns the same answer.
- Coins are stored as one number, `total_cp`. Python splits it into pp, gp, sp and cp and
  builds the badge text.
- Edits go through `campaign_service.editing()`, which holds the lock that deleting a
  campaign needs. They are allowed during a turn: the turn's changes are applied to the
  state as it is when the answer arrives.
- A journal entry without a `turn_id` is a player's note. Notes can be edited and are
  kept out of the prompt; entries by the Dungeon Master are read-only.
  **Consequence:** deleting a turn sets `turn_id` to null, so code that deletes a
  completed turn must delete its journal entries first, or they become notes.
- NPCs are read-only until Phase 5.

## Game page

| File in `static/js/` | Responsibility |
|---|---|
| `app.js` | Plays turns, fetches the state and connects the parts |
| `bubbles.js` | Renders a turn |
| `coins.js` | Coin badge and dialog |
| `drawers.js` | The drawer, the inventory and the people met |
| `journal.js` | Journal entries, notes and the new-entry dot |
| `dom.js`, `api.js` | Shared helpers |

- The drawer is one `<dialog>`: beside the story from 64rem, a modal sheet below that.
- Forms are outside the lists they edit, so new state never clears what is being typed.
- The newest journal entry seen is kept in `localStorage`, per browser and campaign.
- `--visible-height` follows `visualViewport`, because iOS lays the keyboard over the page
  without changing `100dvh`.
- `body[data-ambience]` tints the background. A new track in
  `state_service.AMBIENCE_TRACKS` also needs a colour in `tavern.css`.
- Fonts are in `static/fonts/` with their licences, as the content security policy blocks
  other hosts.
- LLM replies and imported campaigns are untrusted, so text is set with `textContent`.
- The tests run no JavaScript. They only check that the scripts load and that the ids they
  look up exist, so frontend changes need checking in a browser.

## LLM replies

The JSON format is defined by `app/schemas/llm.py` and `app/schemas/state.py`, and shown
to the LLM in `prompt_service.RULES`. Change them together.

`turns.parse_status` records how the reply was read, and `raw_reply` keeps the original:

| Status | Meaning |
|---|---|
| `ok` | Valid, possibly inside code fences or other text |
| `repaired` | Trailing commas were removed |
| `state_rejected` | Messages shown, but invalid `state_changes`, so none were applied |
| `raw_text` | Not usable as JSON; shown as one DM message, with no changes |

Values that are valid but impossible are limited: coins stop at 0, disposition at ±100,
and unknown ambience or missing items are ignored.

A request is retried once after a failed connection or a 429, 500, 502 or 503. Timeouts
are not retried, because the answer may already have been billed.

## LLM settings

- API keys are write-only: responses say whether one is saved and show at most its last
  four characters.
- Changing the custom provider's scheme, host or port removes its key unless a new one is
  sent with it, so a key never reaches another server. Redirects are not followed.
- Provider error text is never passed on, as it may repeat the request.
- The prompt translator has its own provider and model, unused until Phase 4.

## Migrations

`PRAGMA user_version` is the only version source. To change a schema, append a
migration to the tuple in `app/db/migrations.py`; never edit one that has shipped.
Each migration commits together with its version number.

All databases migrate at startup, and imported ones before they are installed. A
campaign that fails is listed as unavailable while the others load. A database newer
than the app is refused.

## Import

Archives are untrusted. Every entry is checked before extraction: path, type,
duplicates, count, total size and compression ratio. Real bytes are counted while
extracting, and images must match their extension's signature.

The database schema must equal the one our migrations produce for its version, which
rules out triggers and views. **Consequence:** changing the text of a shipped
migration, even its whitespace, makes older exports fail to import.

The upload is a raw request body rather than a form, so the session is checked before
anything is written to disk.

## Authentication

- One admin, created with a one-time token printed to the console on first run.
- Passwords use scrypt. Session tokens and recovery codes are stored as SHA-256
  hashes, which is safe because they are long random values.
- TOTP is optional. Each code works once, and enabling it signs out other sessions.
- Five failed attempts per client address within 15 minutes block further attempts.
- Requests that change state must carry the `Origin` in `RPG_PUBLIC_ORIGIN`.

## HTTP API

Errors look like `{"error": {"code": "...", "message": "..."}}`. Everything under
`/api` needs a session except `status`, `setup` and `login`.

| Method and path | Purpose |
|---|---|
| `GET /healthz` | Liveness, no session needed |
| `GET /api/auth/status` | Setup and session state |
| `POST /api/auth/setup`, `login`, `logout` | Account and session |
| `POST /api/auth/totp/setup`, `confirm`, `disable` | Two-factor authentication |
| `GET`, `POST /api/campaigns` | List, create |
| `GET`, `PATCH`, `DELETE /api/campaigns/{slug}` | Read, edit, move to trash |
| `GET /api/campaigns/{slug}/export` | Download zip |
| `POST /api/campaigns/import` | Upload zip as the request body |
| `GET /api/campaigns/{slug}/turns` | Latest turns; page back with `before` and `limit` |
| `POST /api/campaigns/{slug}/turns` | Play or retry a turn; waits for the answer |
| `GET /api/campaigns/{slug}/state` | Coins, items, NPCs, ambience, newest DM journal id |
| `POST /api/campaigns/{slug}/coins` | Add coins, or remove with negative amounts |
| `POST /api/campaigns/{slug}/items` | Add an item |
| `PATCH`, `DELETE /api/campaigns/{slug}/items/{id}` | Edit, remove an item |
| `GET`, `POST /api/campaigns/{slug}/journal` | Entries, newest first and paged like turns; add a note |
| `PATCH`, `DELETE /api/campaigns/{slug}/journal/{id}` | Edit, delete a player's note |
| `GET /api/campaigns/{slug}/log` | Story log, `format=md` or `json` |
| `GET`, `PATCH /api/settings` | LLM settings with masked keys |
| `GET /api/settings/models` | Models offered by `provider` |
