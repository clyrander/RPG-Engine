# RPG Engine v2 documentation

RPG Engine is a self-hosted, single-admin role-playing game with a language model (LLM) as
the Dungeon Master. The LLM tells the story. The app rolls the dice, does the D&D 5e math
and stores the state.

## Pages

| Page | Read it to |
|---|---|
| [Setup](setup.md) | Install with Docker Compose, keep data, back up and upgrade |
| [Local setup](local-setup.md) | Run everything on one computer with Ollama and ComfyUI |
| [Configuration](configuration.md) | Look up environment variables, settings and fixed limits |
| [Architecture](architecture.md) | Understand the code, database, turns, Undo and the notebook |
| [API](api.md) | Call the HTTP API or change the frontend |
| [Troubleshooting](troubleshooting.md) | Find out why something does not work |

The [README](../README.md) covers running from source and reverse proxies.
[ARCHITECTURE.md](../ARCHITECTURE.md) has the detailed design notes.

## Core features

- **Story:** separate messages for the Dungeon Master, characters and dice checks. Turns can
  be undone, reworded or regenerated with the same dice.
- **Rules:** D&D 5e sheets for levels 1 to 20, checks, damage, spell slots, rests, death
  saves and XP, based on the SRD 5.2.1.
- **State:** coins, inventory, journal, quests, people and relationships.
- **World:** an optional hex map per campaign, with travel, weather, realms and rumors.
- **Memory:** older turns are condensed into a summary that the player can correct.
- **Secret notebook:** a hidden main plot, side plots, threats and facts for the Dungeon
  Master.
- **Images:** optional scene pictures and portraits from ComfyUI, OpenRouter or an
  OpenAI-compatible image server.
- **Transfer:** campaign export and import as zip, and story logs as Markdown or JSON.

## How the pieces fit together

```text
Browser (HTML + plain JavaScript)
   |  JSON over HTTP, session cookie
   v
FastAPI app, one process
   |-- SQLite: global.db              account, sessions, settings, campaign list
   |-- SQLite: campaigns/<slug>/      campaign.db and picture files
   |-- LLM server                     OpenRouter, or OpenAI-compatible such as Ollama
   `-- Image server (optional)        ComfyUI, OpenRouter or OpenAI-compatible
```

The browser never contacts the LLM or image server; the app does. Their addresses must
therefore be reachable **from the app**, which matters when it runs in a container.

One turn works like this:

1. The browser sends the player's text.
2. The app rolls ten d20 and builds a prompt from the story and the state.
3. The LLM returns JSON with messages and requested state changes.
4. The app validates the JSON, calculates the results and saves everything in one
   transaction.

[Architecture](architecture.md#a-turn-step-by-step) has the full sequence.

## Limitations

- One admin account. There is no multiplayer.
- One server process. Locks are held in memory, so do not run several workers or replicas.
- Monsters have no sheets. The app tracks their hit points during a fight, but the LLM chooses
  them and rolls their attacks from the app's dice.
- Conditions such as *prone* are not tracked, and multiclassing is not supported.
- How well a model follows the JSON format and the rules depends on the model. See
  [local limitations](local-setup.md#limitations-of-local-models).

Planned work is in the [roadmap](../ROADMAP.md).
