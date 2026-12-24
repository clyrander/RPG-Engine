# RPG Engine v2

A self-hosted, single-admin role-playing game with an LLM as the Dungeon Master. The
LLM tells the story; the app rolls the dice, does the D&D 5e math and keeps track of
characters, coins, items and the journal.

## Features

- Chat with separate bubbles for the Dungeon Master, each character and dice checks
- D&D 5e character sheets for levels 1 to 20, with level-ups by XP or milestone
- Checks, damage, healing, spell slots and XP calculated by the app, not the LLM
- Coins always in view, and a drawer with the party, the inventory, the journal and the
  people met
- Edit coins and items yourself, and keep private notes the Dungeon Master never sees
- A tavern look for phones and desktops, tinted by where the story takes place
- OpenRouter, or any OpenAI-compatible server such as Ollama, LM Studio or llama.cpp
- Failed turns keep your text and can be retried, and a turn's changes apply only once
- Undo the latest turn, or regenerate its answer with the same dice. The app asks first if
  that would also discard your own edits
- Multiple campaigns, with zip export/import and Markdown or JSON story logs
- Sign-in with optional two-factor authentication

Still to come: rests and a combat tracker, scene images and ambient sound.
See the [roadmap](rpg_engine_v2_architecture_roadmap_for_cline.md) for the plan and
[ARCHITECTURE.md](ARCHITECTURE.md) for how the app is built.

## Quick start

Developed and tested on Python 3.14. Needs SQLite 3.37 or newer, which normally comes
with Python.

```sh
git clone <repository-url> rpg-engine
cd rpg-engine
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
.venv/bin/python -m app
```

1. Open http://localhost:8000 and enter the setup token printed in the console.
2. Under **Settings**, choose a provider and a Dungeon Master model, then save.
   OpenRouter also needs an API key.
3. Create a campaign and press **Play**. The description is the premise the Dungeon
   Master works from.
4. Open **Party** and add your character. This is optional: without character sheets, the
   Dungeon Master handles modifiers and damage itself.

For a local LLM, choose the custom provider. The address must be reachable from the
machine running the app; for Ollama on that machine it is `http://localhost:11434/v1`.

Each turn sends the recent story and campaign state to your provider, which may charge
for it.

## Network setups

Copy the example that fits into `.env` and restart the app. `RPG_PUBLIC_ORIGIN` must be
exactly what the browser's address bar shows: scheme, host and any port, without a path.
At any other address pages load, but every change is rejected with `bad_origin`.

### This computer only

```sh
RPG_HOST=127.0.0.1
RPG_PORT=8000
RPG_PUBLIC_ORIGIN=http://localhost:8000
RPG_COOKIE_SECURE=false
RPG_TRUSTED_PROXIES=
```

Use `localhost`, not `127.0.0.1`: they are different origins.

### Home network over HTTP

Replace `192.168.1.50` with the address of the computer running the app.

```sh
RPG_HOST=0.0.0.0
RPG_PORT=8000
RPG_PUBLIC_ORIGIN=http://192.168.1.50:8000
RPG_COOKIE_SECURE=false
RPG_TRUSTED_PROXIES=
```

**Only do this on a network you trust.** Without HTTPS, your password and session cookie
can be read by others on it. Never forward this port from the internet.

With `RPG_COOKIE_SECURE=true` over HTTP, the browser drops the cookie and you return to
the sign-in page every time.

### HTTPS behind Nginx Proxy Manager

```sh
RPG_HOST=0.0.0.0
RPG_PORT=8000
RPG_PUBLIC_ORIGIN=https://rpg.example.com
RPG_COOKIE_SECURE=true
RPG_TRUSTED_PROXIES=172.18.0.2
```

Add a proxy host in Nginx Proxy Manager:

- **Details:** scheme `http`, port `8000`, and the address of the computer running the
  app. If the proxy runs in Docker, `127.0.0.1` is the proxy's own container, so use the
  computer's network address.
- **SSL:** select a certificate and turn on **Force SSL**.
- **Advanced:** allow large imports and slow answers from the Dungeon Master:

```nginx
client_max_body_size 500m;
proxy_request_buffering off;
proxy_read_timeout 600s;
proxy_send_timeout 600s;
```

`RPG_TRUSTED_PROXIES` is the address the app sees the proxy connect from. To find it,
open the site through the proxy and read the start of the new line in the app's console:

```text
INFO:     172.18.0.2:51234 - "GET /login HTTP/1.1" 200 OK
```

Here it is `172.18.0.2`. It is usually the container's address when the proxy runs in
Docker on the same computer, and the other computer's address when it does not. A
container's address can change when it is recreated; give it a fixed one, or list its
Docker network, such as `172.18.0.0/16`.

- **Left empty,** every visitor shares the proxy's address, so one person's failed
  sign-ins lock everyone out for up to 15 minutes.
- **Too broad,** visitors can pretend to be other addresses and avoid that limit. List
  only the proxy.

Firewall the app's port so that only the proxy can reach it.

## Environment variables

Set these in the environment or in `.env`; the environment wins. The LLM provider, API
keys and models are set on the Settings page instead.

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

Run one process only. Locks and startup state are held in memory.

## Backups and recovery

- **Full backup:** stop the app and copy the whole data directory. Keep the copy private:
  `global.db` contains your **unencrypted API keys**, the password hash and the 2FA
  secret. So do the copies of it in `data/backups/`.
- **One campaign:** use Export. It contains the story and your private notes, but no API
  keys. Imports always create a new campaign.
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

## Development

```sh
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest
```

The tests use a fake LLM provider, so they need no API key and cost nothing.

## License

[MIT](LICENSE). The fonts in `static/fonts/` are under the SIL Open Font License; their
licences are in the same folder.

The rules data in `app/data/srd_5e.json` was extracted from the SRD and rearranged as JSON:

> This work includes material from the System Reference Document 5.2.1 (“SRD 5.2.1”) by
> Wizards of the Coast LLC, available at https://www.dndbeyond.com/srd. The SRD 5.2.1 is
> licensed under the Creative Commons Attribution 4.0 International License, available at
> https://creativecommons.org/licenses/by/4.0/legalcode.
