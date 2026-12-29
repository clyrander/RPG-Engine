# Architecture

[Documentation](index.md) · [API](api.md) · [Configuration](configuration.md)

This page explains the main parts. [ARCHITECTURE.md](../ARCHITECTURE.md) records the detailed
design decisions and their consequences.

**Principle:** Python and SQLite own rules, state and math. The LLM narrates and asks for
changes in JSON, which Python validates before applying.

## Layers

| Path | Responsibility |
|---|---|
| `app/main.py` | App factory, startup, error responses |
| `app/middleware.py` | Body limits, `Origin` check, security headers |
| `app/dependencies.py` | Database connection, session and client address |
| `app/routers/` | HTTP endpoints; they call services |
| `app/services/` | Game logic, prompts, and LLM and image clients |
| `app/schemas/` | Pydantic models for requests, responses, LLM replies and state |
| `app/db/` | Connections, migrations and the campaign list |
| `app/data/` | SRD tables, world data and the default ComfyUI workflow |
| `templates/`, `static/` | Page shells and plain JavaScript modules, with no build step |

`python -m app` starts one Uvicorn process. At startup the app creates the data folders,
empties `tmp/`, migrates all databases and removes picture files that no row refers to. On the
first run it also prints the setup token.

Most endpoints are ordinary `def` functions, which FastAPI runs in a thread pool. A slow LLM
call therefore does not block the event loop.

**Run one process only.** Which campaigns are playing a turn, which pictures are being made and
the setup token are held in memory.

## Databases

SQLite is used directly, without an ORM. Connections turn on foreign keys and wait up to 10
seconds for a lock, and the databases use WAL mode. Transactions start with `BEGIN IMMEDIATE`,
which takes the write lock at once.

### `global.db`

| Table | Contents |
|---|---|
| `campaigns` | Slug, name, premise, rules tag, content rating, dates |
| `admin` | The one account, with password hash and TOTP secret |
| `sessions`, `recovery_codes` | SHA-256 hashes instead of the tokens and codes |
| `login_attempts` | For limiting failed sign-ins |
| `settings` | LLM and image settings and API keys, as key and value |

### `campaigns/<slug>/campaign.db`

| Table | Contents |
|---|---|
| `turns` | Player text, kind, status, dice, raw reply, snapshots |
| `messages` | What is shown for each turn, with the app's own dice |
| `campaign_state` | One row: coins, combat and ambience |
| `inventory_items`, `npcs`, `quests` | Items, people met and quests |
| `journal_entries` | The Dungeon Master's entries, and the player's notes (no `turn_id`) |
| `characters` | Sheets; lists and maps are JSON |
| `relationships`, `relationship_events` | Feelings and memories |
| `story_summaries` | Summaries, each tied to the last turn it covers |
| `scene_images` | Picture file and prompt per turn |
| `image_drafts` | Image prompts waiting for review or painting |
| `locked_images` | Pictures kept when replaced, and what restoring them needs |
| `world`, `world_hexes`, `world_landmarks`, `world_realms`, `world_relations`, `world_events` | The map, its clock and rumors |
| `world_journeys` | One row with the number of journeys and a secret encounter that waits, as JSON |
| `dm_notebook` | One row with the secret notebook as JSON |
| `combat` | One row with the fight going on as JSON |
| `campaign_meta` | Key and value table. `bible` is the blueprint the campaign was made from, and `world_layout` is where its places are |

## Migrations

The version is SQLite's `PRAGMA user_version`. `app/db/migrations.py` has one tuple per
database type: 3 migrations for `global.db` and 21 for `campaign.db`.

| Campaign version | Added |
|---|---|
| 1–2 | Metadata; turns, messages, state, items, NPCs, journal |
| 3 | Characters |
| 4 | `turns.state_after` |
| 5 | Scene images |
| 6 | Death saves |
| 7 | Relationships |
| 8 | The world |
| 9 | Rests, out-of-character turns, feature uses |
| 10–11 | Quests; story summaries |
| 12–13 | Edited messages; dice per message |
| 14 | Character profiles |
| 15 | The secret notebook |
| 16 | Turn order and enemies |
| 17 | Journeys, and the author's names of places |
| 18 | Optional LoRA of a character |
| 19 | Locked pictures |
| 20–21 | Scene briefs; image drafts |

- An existing database is copied to `data/backups/` before it is migrated.
- Each migration commits together with its version number.
- A campaign that fails is marked unavailable, and the others still load. A failure in
  `global.db` stops the app.
- A database newer than the app is refused.

To change the schema, append a migration and add its checksum to `tests/test_migrations.py`.
Never edit one that has shipped: imports compare the schema text exactly.

## A turn, step by step

`turn_service` runs this for `POST /turns`:

1. Return the stored turn if this `client_turn_id` is already complete.
2. Reserve the campaign in memory. A second turn gets `409 turn_in_progress`.
3. Check the LLM settings, then save a `pending` turn with ten d20 rolls.
4. Work out death saves for dying characters, so the LLM knows the results.
5. Plan the secret notebook if there is none yet. This is a separate LLM request.
6. Build the prompt and call the LLM. No transaction is open meanwhile.
7. Parse the reply and calculate the party's checks. If the story contradicts them, or the state
   changes are invalid, ask the LLM [once more](configuration.md#correcting-mistakes).
8. In **one transaction**: save the state before, apply death saves and changes, move the
   notebook on, save the state after, store the messages and mark the turn `complete`.
9. In the background, summarize older turns if there are enough of them. Journal entries and
   major relationship events from those turns are pointed out to the LLM.

If steps 4 to 8 fail, the turn becomes `failed` and its changes are not applied. A plan saved
in step 5 is kept. A retry uses the same dice.

Out-of-character turns skip death saves and the notebook. A rest uses the same flow, and a
quiet rest calls no LLM. Only `POST /turns` starts step 9.

### Dice

- The pool comes from Python's `secrets` module. The LLM sees the rolls and is told to use them
  in order.
- For a character with a sheet, the LLM names the check and its DC. Python takes the next roll
  or rolls, adds the modifier from the sheet and writes the result.
- The LLM narrates before Python calculates. If they disagree, the LLM may correct the reply
  once, with the same checks and rolls. If they still disagree, the line says how the story
  told it.
- Damage and healing given as dice, such as `2d6+3`, are rolled by Python.
- Death saves use rolls from the end of the pool, which are left out of the LLM's list.
- Checks for anyone without a sheet, such as monsters, are the LLM's own text.
- If the LLM writes a party member's check as text too, the app cannot calculate it. The server
  log then has a line starting with `unstructured_check`.

### Reading the reply

`llm_parser` finds the JSON in prose or code fences and can remove trailing commas. The result
is saved in `turns.parse_status`:

| Status | Shown | State changes |
|---|---|---|
| `ok` | Messages | Applied |
| `repaired` | Messages | Applied |
| `state_rejected` | Messages, with a note | None applied |
| `raw_text` | The text as one message, with a note | None applied |

An invalid relationship, quest or world update is left out by itself. Valid values are limited:
coins stop at 0, for example. The turn then says that the party lacked the coins or items.

## Undo and snapshots

Each completed turn has two JSON snapshots, `state_before` and `state_after`. They hold coins,
combat, ambience, items, people, characters, relationships, quests, the notebook and the world,
but not the journal. Only the latest 20 are kept.

Only the latest completed turn can be undone. Repeat Undo to go further back.

1. Compare `state_before` with `state_after` to find the parts that the turn changed.
2. Compare `state_after` with the current state to find what the player has edited since.
3. If an edited part would be rolled back, answer `409 edits_would_be_lost`. The browser asks,
   and sends `discard_edits: true` if the player agrees.
4. Restore the changed parts and delete the turn, its messages and its journal entries.
   Unchanged parts, the player's notes, portraits and character profiles stay as they are.

Regenerate does the same and then plays the text again with the same dice. The old answer is
gone before the LLM is asked, so a failure leaves a failed turn that can be retried.

## The hidden DM notebook

The notebook gives the Dungeon Master a plan without showing it to the player.

| Part | Behavior |
|---|---|
| Main plot | A truth, 2 to 8 discoveries and possible endings. It has no clock and waits for the player |
| Acts | Only in a plot written in a blueprint. An act ends when its milestones are reached or failed, or without any, when its discoveries are made. Later discoveries wait for their act |
| Side plots | Offered as leads, at most one per turn and with pauses between them |
| Threats | One is active at a time. It moves on by days in the world, or by turns without a world |
| Facts | At most 80 hidden truths, shown to the LLM when they concern the scene |

- **Planning:** the LLM makes the plan before the first in-character turn. If that fails, the
  turn is played without one, and the app waits five turns before it tries again.
- **Prompt:** the LLM gets the truth, what has been discovered, the next discovery and what
  concerns this scene. It does not get the later discoveries.
- **Updates:** a reply can end with `dm_notebook`. Python decides the pace, and accepts only the
  discovery that was next and milestones of the current act.
- **Failures and escalation:** what they lead to is written by the author. The LLM sees it as a
  fact from the turn after it happened.
- **Undo:** the notebook is rolled back with the turn, without a warning.

**What "hidden" means:** no API response, story log, summary request or image request includes
the notebook. If a reply cannot be read, the text from `dm_notebook` on is cut before it is
shown. The notebook is **not encrypted**: it is readable in `campaign.db` and in exported
zip files. That the story itself does not give secrets away is only an instruction to the LLM.

## What the author put on the map

A campaign made from a blueprint with places on the map also has these:

- **Hidden places** appear when the party enters or passes beside them, or when the LLM names them.
  Python knows where they are, so the LLM cannot put them anywhere else.
- **Regions** that the players know are realms. The land outside them has generated ones.
- **Rumors** are heard on the first visit to a place and as days pass. What is behind them is only
  told to the LLM.
- **Encounters** are rolled by Python after a journey, with a chance of 30%. The LLM gets the result
  in the next ordinary turn. Regenerate makes the same roll again. One that waits is as secret as
  the notebook, and is rolled back with the turn.

## Images

A picture cannot make a turn fail. The Dungeon Master describes each scene briefly, an LLM
turns that into an image prompt when asked, and the image server draws it once the player has
approved the prompt. For ComfyUI, the app
posts the workflow to `/prompt`, polls `/history/{id}` every second and fetches the file from
`/view`. Files must be PNG, JPEG or WebP.

A campaign made from a blueprint can add a [style](configuration.md#images) to the settings. The
first LLM is also told what people and places in the scene look like, if the player knows them.

The gallery (`/gallery`) lists the files of every campaign. A picture is kept while a turn or a
character uses it, or while it is locked. Anything else is deleted when it is replaced, and at
startup. A locked picture can be restored as long as its turn or character is still there.

## Security

- Passwords use scrypt. Session cookies are `HttpOnly` and `SameSite=Strict`.
- Requests that change something must have the configured `Origin`.
- The content security policy only allows scripts and styles from the app itself.
- Redirects from LLM and image servers are not followed, so keys stay with the chosen server.
- Imported zip files are checked for paths, types, size, compression, schema and content.

## Tests

```sh
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest
```

The tests use fake LLM and image servers. They run no JavaScript, so check frontend changes in a
browser.
