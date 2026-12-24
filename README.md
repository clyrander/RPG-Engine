# RPG Engine v2

A self-hosted, single-admin RPG campaign engine. Phase 0 provides sign-in with
optional 2FA, multiple campaigns, and zip export/import. See
[ARCHITECTURE.md](ARCHITECTURE.md) for the design.

## Run locally

Developed on Python 3.14.

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
cp .env.example .env
.venv/bin/python -m app
```

Open http://localhost:8000 and enter the setup token printed in the console.
Use exactly the address in `RPG_PUBLIC_ORIGIN`: with the default,
`http://127.0.0.1:8000` shows pages but changes are rejected as a foreign origin.

Run the tests with `.venv/bin/python -m pytest`.

## Settings

Set these in the environment or in `.env`; the environment wins.

| Variable | Default | Purpose |
|---|---|---|
| `RPG_DATA_DIR` | `data` | All persistent data |
| `RPG_HOST`, `RPG_PORT` | `127.0.0.1`, `8000` | Listen address |
| `RPG_PUBLIC_ORIGIN` | `http://localhost:<port>` | Address shown in the browser |
| `RPG_COOKIE_SECURE` | `true` | Send the session cookie over HTTPS only |
| `RPG_TRUSTED_PROXIES` | empty | Proxy IPs/CIDRs whose `X-Forwarded-For` is believed |
| `RPG_MAX_UPLOAD_MB` | `500` | Largest import upload |
| `RPG_MAX_UNCOMPRESSED_MB` | `2048` | Largest import once unpacked |
| `RPG_MAX_IMPORT_FILES` | `5000` | Most entries in an import |

## Behind Nginx Proxy Manager

```sh
RPG_HOST=0.0.0.0
RPG_PUBLIC_ORIGIN=https://rp.clyrander.com
RPG_COOKIE_SECURE=true
RPG_TRUSTED_PROXIES=<address the app sees the proxy connect from>
```

Without `RPG_TRUSTED_PROXIES`, every visitor shares the proxy's address, so one
person's failed sign-ins lock everyone out for up to 15 minutes. List only the
proxy: a trusted address can claim to be any client. Firewall the app's port so that
only the proxy can reach it.

Put this in the proxy host's Advanced tab to allow large imports:

```nginx
client_max_body_size 500m;
proxy_request_buffering off;
proxy_read_timeout 600s;
proxy_send_timeout 600s;
```

Run one process only. Locks and startup state are held in memory.

## Backups and recovery

- **Full backup:** stop the app and copy the whole data directory. It contains
  password hashes and the 2FA secret, so keep the copy private.
- **One campaign:** use Export. Imports always create a new campaign.
- **Before migrations:** the old database is copied to `data/backups/`. These copies
  are never deleted automatically.
- **Deleted campaigns:** they stay in `data/trash/` until you remove them.

To restore a deleted campaign, stop the app and run this from the project folder with
the right trash folder. It changes nothing if the slug is in use again.

```sh
.venv/bin/python - data/trash/<folder> <<'EOF'
import json, sys
from pathlib import Path
from app.config import load_settings
from app.db import global_db
from app.db.campaign_db import campaign_dir
from app.db.connection import open_db, transaction

settings, source = load_settings(), Path(sys.argv[1])
campaign = json.loads((source / "registry.json").read_text(encoding="utf-8"))
with open_db(settings.global_db_path) as conn, transaction(conn):
    global_db.insert_campaign(conn, campaign)
    source.rename(campaign_dir(settings, campaign["slug"]))
EOF
```
