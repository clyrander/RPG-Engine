# Architecture

The [roadmap](rpg_engine_v2_architecture_roadmap_for_cline.md) describes all phases.
This file describes what is built: **Phase 0**.

## Principle

Python and SQLite own rules, state and math. The LLM (from Phase 1) only narrates and
returns JSON that Python validates and applies.

## Layout

| Path | Responsibility |
|---|---|
| `app/main.py` | App factory, startup, error responses |
| `app/config.py` | Settings from the environment |
| `app/middleware.py` | Body limits, origin check, security headers |
| `app/dependencies.py` | Database connection, session and client IP per request |
| `app/routers/` | HTTP only; calls services |
| `app/services/` | Application logic; no HTTP routing |
| `app/schemas/` | Request, response and manifest models |
| `app/db/` | Connections, migrations, campaign registry and paths |
| `templates/`, `static/` | Page shells and plain JavaScript using the API |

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
- Directories are `0700` and databases `0600`. API keys (Phase 1) will be stored
  unencrypted in `global.db`, protected by those permissions and masked by the API.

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
