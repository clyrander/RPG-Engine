# rp-engine

A self-hosted, model-agnostic **Party RPG & narrative engine** built with FastAPI, SQLite, and vanilla HTML/CSS/JS.

Bring your own LLM (OpenRouter, local Ollama, or any OpenAI-compatible endpoint) and your own image generator (local ComfyUI, Together, or Fal). No subscriptions, no cloud lock-in, no content filters you didn't ask for.

> **Disclaimer:** I'm just an electrician, not a software developer. I don't do DevOps — I just click approve in Cline, drink coffee, and hope it works. If anything breaks, take it up with Claude and Gemini.

## Features
- **Two modes:** Classic `narrative` stories and full `party_rpg` campaigns.
- **Character Creator & Party Panel:** Build your party with race, class, attributes, HP/AC tracking, and AI-generated portraits.
- **d20 Dice & Turn Rollback:** Quick ability check buttons, clickable roll requests from the GM, and automatic HP/state rollback on regenerate.
- **Levels, Inventory & Journal:** XP and level-ups, a shared silver purse, per-character items, and discovered clues, all updated by the GM as the story unfolds.
- **World Creator & Maps:** Generate worlds from `small` to `gargantuan` with parchment maps, clickable pins, and automatic Codex import.
- **Bring Your Own AI:** Works with any OpenAI-compatible LLM endpoint and supports local ComfyUI workflows for portraits, scenes, and maps.
- **Self-hosted & Private:** Runs in a single Docker container with SQLite, local auth, and optional 2FA/TOTP.

## Quick Start (Docker)

```bash
git clone [https://github.com/clyrander/RPG-Engine.git](https://github.com/clyrander/RPG-Engine.git)
cd RPG-Engine
docker compose up -d --build
```

Open `http://localhost:8095` (or your server IP), complete setup, and head to **Settings** to plug in your LLM and optional image provider.

### Local ComfyUI Tip
If ComfyUI runs on another machine or container, use its LAN IP (not `localhost`) in **Settings** and drop your workflow JSON inside `./data/`, referencing it as `/app/data/your_workflow.json`.

## License
MIT License — see `LICENSE` for details.
