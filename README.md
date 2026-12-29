<p align="center"><img src="static/logo.png" alt="RPG Engine logo: a brass lantern shaped like a d20" width="220"></p>

# RPG Engine v2

[![License: PolyForm Noncommercial 1.0.0](https://img.shields.io/badge/license-PolyForm%20Noncommercial%201.0.0-c99c52)](LICENSE)

A self-hosted, single-admin role-playing game with an LLM as the Dungeon Master. The
LLM tells the story; the app rolls the dice, does the D&D 5e math and keeps track of
characters, coins, items and the journal.

**Current version: v0.4.1.** The app is under active development. Earlier releases were numbered
up to v1.1.3a; they are older, despite the higher numbers.

> **Fair warning:** this was built by an electrician as a hobby, not by a software studio.
> The wiring in my walls is up to code; the wiring in here is merely tested. Keep backups,
> and expect the occasional flicker.

## Features

- A setup wizard for the first start, and a wizard for new campaigns with a map preview and
  quick-fill for characters. Tap **?** for help with a field
- Start a campaign blank, from a ready-made one or from a `.json` file, and write as much of its
  places, people, factions and plot as you like. Secrets stay hidden until you ask for them
- Or write a few sentences and let your model draft the campaign. It can also fill in, expand or
  rewrite single parts, without touching the rest
- Chat with separate bubbles for the Dungeon Master, each character and dice checks
- D&D 5e character sheets for levels 1 to 20, with level-ups by XP or milestone
- Checks, damage, healing, spell slots and XP calculated by the app, not the LLM
- Short and long rests that restore hit points, Hit Dice, spell slots and features such as
  Rage and Channel Divinity, quietly or played as a scene. The buttons are under **Party**
- Death saving throws rolled by the app each turn
- Fights with initiative and enemies tracked by the app: a slim strip shows the turn order,
  whose turn it is, and who is *Bloodied* or defeated
- Coins always in view, and a drawer with the party, the inventory, the journal and the
  people met
- Species from the SRD, and a personality, backstory, secrets and goals for each character,
  which the Dungeon Master weaves in when they fit
- Companions with a starting disposition, who can be open to romance if you want that
- Portraits for characters, uploaded or painted by your image server. Tap one to enlarge it
- Quests that follow the story, and a summary of older turns, so that long campaigns are
  remembered. See and correct both under **Journal**
- Characters who remember: feelings toward the party and each other change with the story.
  Passing moods fade, while betrayals and rescues last. See and change them under
  **Journal → People**
- A world of its own for each campaign: a hex map that grows as you travel, realms with
  their quarrels, weather, and rumors that change as days pass. See it under **Map**
- A secret notebook for the Dungeon Master, with a main plot, side plots, threats and hidden
  facts. The main plot waits for you, while threats move on as days pass
- A content rating for each campaign, from general to explicit. It is general by default
- Edit coins and items yourself, and keep private notes the Dungeon Master never sees
- A tavern look for phones and desktops, tinted by where the story takes place
- OpenRouter, or any OpenAI-compatible server such as Ollama, LM Studio or llama.cpp
- Failed turns keep your text and can be retried, and a turn's changes apply only once
- Undo the latest turn, reword its answer, or regenerate it with the same dice. The app asks
  first if that would also discard your own edits
- Talk to the Dungeon Master outside the story with **OOC** or `/ooc`
- Optional 3D dice that land on what the app has rolled. Turn them on in the ☰ menu
- Optional ambient sound that follows the story, with sound files of your own
- Optional pictures of the story from ComfyUI, OpenRouter or an OpenAI-compatible server
- Multiple campaigns, with zip export/import and Markdown or JSON story logs
- Sign-in with optional two-factor authentication
- Can be installed as an app on phones and desktops, over HTTPS or on `localhost`

Still to come:

- Next: other UI themes and custom currencies
- Later: multiplayer and Discord integration

See the [roadmap](ROADMAP.md) for the plan and
[ARCHITECTURE.md](ARCHITECTURE.md) for how the app is built.

## Documentation

- [Overview](docs/index.md): start here for all pages
- [Setup with Docker](docs/setup.md): install, volumes, backups and upgrades
- [Local setup](docs/local-setup.md): everything on one computer with Ollama and ComfyUI
- [Configuration](docs/configuration.md): every environment variable and setting
- [Troubleshooting](docs/troubleshooting.md): common problems and what to check first

## Quick start

With Docker, run `docker compose up -d --build` and follow [Setup](docs/setup.md). To run from
source:

Developed and tested on Python 3.14. Needs SQLite 3.37 or newer, which normally comes
with Python.

```sh
git clone https://github.com/clyrander/RPG-Engine.git rpg-engine
cd rpg-engine
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
.venv/bin/python -m app
```

1. Open http://localhost:8000 and enter the setup token printed in the console. The setup
   wizard then creates your account. Every step after that can be skipped and done later
   under **Security** or **Settings**.
2. Choose the provider and model for the Dungeon Master, and press **Test connection**.
   OpenRouter also needs an API key.
3. Press **Create your first campaign**, or import one. The campaign wizard has five steps:
   - **Start:** begin blank, from a ready-made campaign, from a file or from an idea of your own
     that your model turns into a draft. A draft takes two requests, which may cost money.
   - **Review:** the premise is what the Dungeon Master works from. The **content
     rating** is General unless you change it here or later under **Edit**. Your provider and
     model may still refuse scenes that the rating allows.
   - **World:** choose where the story starts and reroll the map until you like it, or play
     without one. Places that your campaign puts on the map are shown, apart from hidden ones.
     Realms and other places get made-up names, which you can change under **Map**.
   - **Party:** add your character and any companions, or leave them for later. Without
     character sheets, the Dungeon Master handles modifiers and damage itself.
   - **Create:** look everything over. Nothing is saved before this.

Campaigns from before the map have it off until you create a world under **Map**.

For a local LLM, choose Ollama or the custom provider. The address must be reachable from
the machine running the app; for Ollama on that machine it is `http://localhost:11434/v1`.
If the address has no path, the app adds `/v1`.

Each player character made before the first turn adds 15 gp to the purse, which the whole
party shares.

Each turn sends the recent story and campaign state to your provider, which may charge
for it. When the story has grown long, the app also asks the same model to summarize the
older part, after a turn. An older campaign may need several such requests to catch up.

Before the first turn, or the next one in an older campaign, the app also asks the model for
a secret plot, so that turn takes longer. If that fails, you play on without one and the app
tries again a few turns later. The secrets are never shown in the app, but they are in
`campaign.db` and in exports: do not look there if you want to be surprised.

## Portraits, dice and sound

- **Portraits:** open a character sheet under **Party**. **Upload** crops a picture to a
  square in the browser. **Paint** needs an image provider and a text under **Appearance**.
- **3D dice:** they need WebGL, are set per device, and are skipped if your system asks for
  reduced motion. Tap to skip a roll. They only show results; the app has already rolled.
- **Ambient sound:** the app comes without sound files. Put loops named `tavern`,
  `harbor_night`, `dungeon` and `combat` in `static/audio/`, as `.ogg` or `.mp3`, and a
  sound button appears in the game. Anyone who can reach the app can fetch these files.

## Scene images

Pictures are off until you choose a provider under **Settings → Scene images**. Then press
**Illustrate** below a turn. The app writes an image prompt for you to check, and nothing is
painted until you queue it. You can edit both prompts, approve several at once, and go on
playing. With **Draft a prompt after every turn**, drafts wait under **Image prompts** in the
menu. Undoing or regenerating a turn removes its picture and draft.

A scene with three or more people can mix up their features, so the dialog warns of it. Four
or more are drawn as a view of the place and its mood.

The prompt translator, a text model, writes the prompt from a short description that the
Dungeon Master gives of each turn. Without a translator model of its own, the Dungeon
Master's model is used. Write what characters look like under **Appearance** on their sheets,
in English. **Advanced image settings** on a sheet takes an optional LoRA, which ComfyUI loads
for portraits only.

**ComfyUI:**

1. Set the address, normally `http://localhost:8188`, and save. If ComfyUI runs on another
   computer, start it with `--listen`, and only on a network you trust.
2. Press **Load model list** and choose a checkpoint. The default workflow is for SDXL
   models. For Pony models, start every prompt with `score_9, score_8_up, score_7_up`.

   **Recommended:** an Illustrious-based checkpoint, such as `wai-nsfw-illustrious`, also for
   ordinary, clothed scenes. The built-in prompt translator writes Danbooru tags, with a rating
   tag chosen for each picture (`rating:general`, `rating:questionable` or `rating:explicit`).
   Anime and semi-realistic Illustrious models also tend to handle fantasy species (tieflings,
   dwarves, elves), horns and unusual skin colors much better than realistic Pony models.
3. To use your own workflow, export it with **Export (API)** and paste it under
   **Workflow**. Replace the prompt text with `%prompt%`. You can also use
   `%negative_prompt%`, `%seed%`, `%width%`, `%height%`, `%model%`, `%steps%` and `%cfg%`,
   always in quotes. It needs a Save Image or Preview Image node.
4. If Ollama shares the graphics card, turn on **Free Ollama's graphics memory before
   painting**. Its models are then unloaded once the prompt is written, so the Dungeon
   Master's next answer takes longer. This does not work with LM Studio.

**OpenRouter** uses the same API key as the text models, and pictures may cost money. The
**custom** provider needs a server with `/images/generations`. Neither uses the negative
prompt. Leave the size empty unless the model accepts one in pixels.

A campaign can have a **style of its own**, set under **Style of the pictures** in the New
Campaign wizard. It adds to these settings, and for ComfyUI it can also choose the model.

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

With `RPG_COOKIE_SECURE=true` over HTTP, the browser drops the cookie and you cannot sign
in. The sign-in page then says so. Installing the game as an app needs HTTPS too.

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

Set these in the environment or in `.env`; the environment wins. The LLM and image
providers, API keys and models are set on the Settings page instead.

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
| `RPG_LOG_LEVEL` | `INFO` | `DEBUG` also logs the prompts sent to ComfyUI |

Run one process only. Locks and startup state are held in memory.

## Backups and recovery

- **Full backup:** stop the app and copy the whole data directory. Keep the copy private:
  `global.db` contains your **unencrypted API keys**, the password hash and the 2FA
  secret. So do the copies of it in `data/backups/`.
- **One campaign:** use Export. It contains the story, its pictures and your private notes,
  but no API keys. Imports always create a new campaign,
  and one rated for adults becomes General. Many pictures can make the file
  larger than `RPG_MAX_UPLOAD_MB`, which then has to be raised before importing it.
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

The tests use fake LLM and image servers, so they need no API key and cost nothing.

## License

The code is source-available under the
[PolyForm Noncommercial License 1.0.0](LICENSE), copyright 2026 clyrander:

- **Free for noncommercial use.** Play it, host it for yourself, change it and share it.
  This includes personal use and hobby projects, and organizations such as schools and
  charities. Copies must come with the license and its `Required Notice` line.
- **Commercial use needs written permission.** That includes selling the app or offering it
  as a paid service. Contact clyrander first.

This is a summary; the [license](LICENSE) is what applies. Some parts have licenses of their
own, which do allow commercial use:

- **Fonts:** those in `static/fonts/` are under the SIL Open Font License. Their licenses
  are in the same folder.
- **3D dice:** `static/vendor/dice-box-threejs/` holds
  [dice-box-threejs](https://github.com/3d-dice/dice-box-threejs) 0.0.12, which includes
  three.js and cannon-es. All three are under the MIT License, included in that folder.
- **Rules data:** `app/data/srd_5e.json` is under
  [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). It was extracted from the SRD
  and rearranged as JSON:

> This work includes material from the System Reference Document 5.2.1 (“SRD 5.2.1”) by
> Wizards of the Coast LLC, available at https://www.dndbeyond.com/srd. The SRD 5.2.1 is
> licensed under the Creative Commons Attribution 4.0 International License, available at
> https://creativecommons.org/licenses/by/4.0/legalcode.
