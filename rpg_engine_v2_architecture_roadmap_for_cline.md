# RPG Engine v2 — Complete Architecture & Implementation Roadmap

> **Instructions for Cline (Start in Plan Mode):**
> Read this entire specification before writing any code. We are building this cleanly **phase by phase** (Phase 0 through Phase 9). Do NOT implement multiple phases at once. Always start by proposing the file structure and exact implementation plan for the requested phase, wait for approval, and then build.

## Status

The phases below are the original specification, and some details were built differently. [ARCHITECTURE.md](ARCHITECTURE.md) describes what the app actually does.

| Phase | Status |
|---|---|
| 0: Foundation, campaigns, export/import | Done |
| 1: Structured replies and chat bubbles | Done |
| 2: Tavern UI, currency and drawers | Done |
| 3: D&D 5e levels 1–20 | Done |
| 4: Scene images | Done with ComfyUI, OpenRouter and OpenAI-compatible servers |
| 5: Forever-campaign features | Done, except initiative order (after v1.0) |
| 6: Relationships and content rating | Done |
| 7: The world | Done |
| 8: Onboarding, branding and license | Done |
| 9: Gameplay gaps | Done |

---

## Core Architectural Principle
* **Python / SQLite owns ALL rules, state, math, currency, inventory, relationships, and migrations.**
* **The LLM owns ONLY narration, dialogue, character voice, and scene-to-prompt translation** via strict, parsed JSON responses.
* **Tech Stack:** FastAPI (Python), SQLite (one `.db` file per campaign + one `global.db`), Vanilla HTML/CSS/JS (or lightweight modular frontend) with PWA support (`manifest.json`, `100dvh` mobile-first layout).

---

## Directory Structure (Target)
```text
/
├── app/
│   ├── main.py                 # FastAPI app, routes, middleware
│   ├── config.py               # Environment & settings helpers
│   ├── db/
│   │   ├── global_db.py        # Admin auth/2FA, API keys, global settings, campaign registry
│   │   ├── campaign_db.py      # Per-campaign SQLite connection & schema migrations
│   │   └── migrations.py       # PRAGMA user_version / ALTER TABLE auto-migrator
│   ├── services/
│   │   ├── llm_service.py      # OpenRouter/LLM calls, JSON repair, retry logic
│   │   ├── rules_engine.py     # Deterministic D&D 5e Level 1–20 rules & SRD JSON
│   │   ├── image_service.py    # 2-step prompt translator + backend router
│   │   ├── memory_service.py   # Rolling summary & active quests compressor
│   │   └── export_service.py   # .zip campaign export/import with Zip Slip protection
│   └── data/
│       └── srd_5e.json         # XP thresholds, proficiency scaling, 18 skills, classes
├── static/
│   ├── css/tavern.css          # Tavern theme, 100dvh mobile layout, drawers
│   ├── js/app.js               # State, bubble renderer, drawers, combat HUD
│   ├── audio/                  # Local ambient MP3 loops (tavern, harbor, dungeon, combat)
│   └── manifest.json           # PWA manifest
├── data/
│   ├── global.db
│   └── campaigns/
│       └── <slug>/
│           ├── campaign.db
│           └── assets/         # Avatars & generated scene images
├── ARCHITECTURE.md
└── requirements.txt
```

---

## Phase 0: Foundation, Multi-Campaign & Export/Import
* **Database Separation:**
  * `global.db`: Stores auth/2FA, global API keys, image backend settings, and the campaign registry (`slug`, `display_name`, `description`, `system_tag`, `created_at`, `last_played_at`).
  * `data/campaigns/<slug>/campaign.db`: Isolated SQLite database per campaign.
* **Renameable Campaigns:**
  * `slug` (immutable filesystem/DB identifier, e.g., `veleria_01`).
  * `display_name` (human-readable name shown in UI, e.g., *"Veleria — Hamnkonspirationen"*).
  * Provide `PATCH /api/campaigns/{slug}` to rename cleanly without touching files.
* **Schema Versioning & Migrations:**
  * Track `PRAGMA user_version` (or `schema_version` table) in every `campaign.db`.
  * Auto-run missing migrations on app startup and immediately after importing a campaign.
* **Campaign Export / Import (`.zip`):**
  * **Export:** Bundles `campaign.db`, `assets/`, and `manifest.json` (`display_name`, `slug`, `exported_at`, `schema_version`). Optional Markdown/JSON log export.
  * **Import Security:** Enforce max upload size, prevent **Zip Slip** (reject paths containing `..` or starting with `/`), and whitelist `assets/` file extensions (`.png`, `.jpg`, `.jpeg`, `.webp`). Run migrations on imported DB.

---

## Phase 1: Structured JSON Output & Separate Chat Bubbles
* **Strict LLM JSON Contract:**
  ```json
  {
    "messages": [
      {
        "speaker": "DM | CharacterName",
        "type": "narration | character | dice_check",
        "action": "optional short italic action",
        "text": "dialogue or narration"
      }
    ],
    "state_changes": {
      "currency_delta": { "pp": 0, "gp": 0, "sp": 0, "cp": 0 },
      "add_items": [],
      "remove_items": [],
      "journal_entry": null,
      "npc_updates": [
        { "name": "NPC Name", "disposition_delta": 0, "note": "optional" }
      ],
      "in_combat": null,
      "ambience": null
    }
  }
  ```
* **JSON Repair & Fallback:**
  * Strip markdown code fences (```` ```json ... ``` ````) and handle trailing commas before parsing.
  * If parsing still fails, gracefully render the raw text as a single `DM` narration bubble without crashing.
* **Idempotency & Loading State:**
  * Apply `state_changes` **strictly once** per generated turn (guard against double-clicks/reloads).
  * Lock the Send button with an atmospheric loading indicator (e.g., *"The DM is consulting the ledger..."*).
* **State Snapshots (Undo / Regenerate):**
  * Save a `state_snapshot` (currency, inventory, journal, NPC dispositions before the turn) attached to each DM turn.
  * Clicking **Regenerate** or **Delete** on the latest turn rolls back all state changes deterministically before re-running.
* **Frontend Bubble Rendering:**
  * `DM`: Full-width/centered dark parchment card with subtle brass border, no avatar.
  * `Character`: Distinct bubble with avatar portrait, character name, subtle class-colored accent border, and optional italic `action` line.
  * `dice_check`: Compact system pill rendered inline between bubbles.

---

## Phase 2: Tavern UI, Persistent Currency & Quick-Access Drawers
* **Tavern Theme (`tavern.css`):**
  * Deep warm oak/walnut background (`#16110e` → `#1f1712`) with subtle vignette.
  * Parchment/leather DM bubbles (`#261c16`), warm off-white text (`#eadec9`), aged brass accents (`#c99c52`).
  * Typography: Serif (`Cinzel` for headers/names, `Crimson Pro` or `Lora` for narration/dialogue); clean Sans-serif (`Inter`) for stats, buttons, numbers, and HUD badges.
* **Mobile-First Viewport:**
  * Use `100dvh` (dynamic viewport height) everywhere so mobile virtual keyboards never hide the input bar or Send button.
* **Unified Currency (`total_cp`):**
  * Store a **single integer `total_cp`** in SQLite (`1 pp = 1000 cp`, `1 gp = 100 cp`, `1 sp = 10 cp`; clamp at `>= 0`).
  * Display a compact, **always-visible currency badge** in the top HUD (e.g., `2g 14s`, showing only non-zero denominations or `0s`).
  * Clicking the badge opens a popover/modal showing full `PP · GP · SP · CP` breakdown with manual `+/-` controls.
* **Inventory & Journal Drawers:**
  * Dedicated icon buttons (`Inventory`, `Journal`) directly in the top HUD.
  * **Mobile:** Slide-over / bottom sheet overlays that don't navigate away from the chat.
  * **Desktop:** Collapsible right-hand sidebar panel next to the chat.
  * Subtle notification dot on the Journal icon whenever `state_changes.journal_entry` adds a new note.

---

## Phase 3: Full D&D 5e Level 1–20 Simulator
* **SQLite Character Schema:**
  * `id`, `name`, `role` (PC / Companion / NPC), `class`, `subclass`, `level` (1–20), `xp`
  * `hp_current`, `hp_max`, `temp_hp`, `ac`, `hit_dice_remaining`
  * `abilities` (JSON: `STR`, `DEX`, `CON`, `INT`, `WIS`, `CHA`)
  * `proficiency_bonus` (auto-calculated: +2 lvl 1–4, +3 lvl 5–8, +4 lvl 9–12, +5 lvl 13–16, +6 lvl 17–20)
  * `skill_proficiencies` & `expertise` (all 18 D&D 5e skills + Saving Throws)
  * `unlocked_features` (JSON array, e.g., `["Second Wind", "Action Surge", "Extra Attack"]`)
  * `spell_slots` (JSON: max/current per spell level)
  * `visual_prompt` (fixed English visual tags for consistent image generation)
  * `avatar_path` (relative path inside `assets/`)
  * `trust_note` (party chemistry / attitude toward the player)
* **Deterministic Rules Engine (`rules_engine.py` + `srd_5e.json`):**
  * All modifiers, HP scaling, spell slot tables, and proficiency bonuses are calculated in Python.
  * **Level-Up Modal:** Triggered when XP passes a threshold (or manually via milestone). Lets the player pick ASI vs. Feat, subclass (at level 3), and new spells.
  * **Prompt Injection:** Inject a compact JSON summary of current party stats, HP, remaining spell slots, and unlocked features into every LLM turn so the DM stays mechanically accurate.

---

## Phase 4: 2-Step Scene Image Generation (Full NSFW & Local Support)
* **Step 1 — Text LLM Prompt Translator:**
  * Separate setting: `prompt_translator_model` (allows using an uncensored model via OpenRouter or local LLM so mature/NSFW scenes are never refused or sanitized).
  * When the user clicks **Illustrate Scene**, send the last 2–4 messages + the active scene characters' **fixed `visual_prompt` tags** from SQLite.
  * Never include character names in the output prompt (use visual tags only).
* **Step 2 — Backend Router (`image_service.py`):**
  * Common interface: `generate_image(prompt, negative_prompt, width, height, reference_images=None) -> bytes`.
  * Selectable backends in `global.db` Settings:
    * **Local: ComfyUI** (supports future IP-Adapter FaceID + Regional Prompting)
    * **Local: Automatic1111 / Forge** (`/sdapi/v1/txt2img`)
    * **Cloud:** OpenRouter / Together / Fal.ai (fallback)
    * **Disabled**
  * Short connection timeout (e.g., `5s`) with a clean UI error toast if the local GPU machine (e.g., RTX 3080) is offline or asleep.
* **Model Prompt Profiles (`PROMPT_PROFILES`):**
  * `pony_sdxl` (CyberPony / Pony XL): Comma-separated booru tags starting with `score_9, score_8_up, score_7_up` + dynamic rating (`rating_safe` / `rating_questionable` / `rating_explicit` based on scene & NSFW toggle). Clean negative prompt blocking *only* artifacts/anatomy issues (`score_6, score_5, score_4, worst quality, low quality, blurry, extra fingers, deformed hands, text, watermark, speech bubble`) — **never** block NSFW tags.
  * `sdxl_realism` (Juggernaut / RealVisXL): Concise visual phrases + camera tags (`35mm film, dramatic candlelight, shallow depth of field`).
  * `flux` (FLUX.1 dev/schnell): Natural English prose (2–4 sentences, ~40–70 words). Skip negative prompt.
  * `sd15`: Classic keyword tags + `masterpiece, best quality, highly detailed`.
* **Character Visual Consistency:**
  * Always inject each present character's locked `visual_prompt` from SQLite.
  * Prepare `reference_images` hook in `generate_image()` for future ComfyUI **IP-Adapter (FaceID)** and **Regional Prompting**.

---

## Phase 5: Forever-Campaign & Quality-of-Life Features
* **Party & NPC Relationships:**
  * NPC table with `disposition` (`-100` to `+100`), status label (Hostile / Wary / Neutral / Friendly / Allied), and notes.
  * Updated automatically via `state_changes.npc_updates` or manually edited in the Journal drawer.
* **Combat Mode:**
  * Toggleable manually or via `"in_combat": true` in LLM JSON.
  * Displays a slim **Initiative Tracker bar** below the top HUD with turn order and simple HP bars (highlighting *Bloodied* at `<50% HP`).
  * **Short Rest / Long Rest** buttons that deterministically restore Hit Dice, spell slots, and rest-based class features.
* **Rolling Summary & Active Quests (`memory_service.py`):**
  * Background task triggered every ~15–20 messages that summarizes older messages into a compact **Story Summary** and updates **Active Quests** in SQLite to keep token costs low and long-term memory sharp.
* **OOC / Director Mode:**
  * Toggle or `/ooc <instruction>` prefix in the chat bar to send direct staging/pacing instructions to the DM without the player character speaking them aloud.
* **Local Ambient Audio:**
  * Top HUD mute/selector button looping local MP3 files from `/static/audio/` (`tavern`, `harbor_night`, `dungeon`, `combat`).
  * Optional automatic crossfade when the LLM sends `"ambience": "<track>"` in JSON.

---

## Phase 6: Relationships & Content Rating (done)
* Feelings between characters and toward the party, with a lasting bond, passing moods and memories. Replaces the NPC dispositions of Phase 5.
* A mature content setting per campaign, off by default and always off after an import.

---

## Phase 7: The World (done)
* A deterministic hex world per campaign: terrain, realms, places, weather and travel.
* An in-game clock, and realms whose relations and rumors change as days pass.

---

## Phase 8: Onboarding, Branding & License (done)
* **First-run setup wizard:** account and optional 2FA, LLM provider with a connection test, optional scene images, and a summary. Every step after the account can be skipped.
* **New Campaign wizard:** campaign and tone, world with seed and preview, and the party with quick-fill.
* `?` help that works by tap, and a notice while no LLM is configured.
* Logo, favicon and `manifest.json`.
* PolyForm Noncommercial License 1.0.0 for the code. The SRD data stays under CC BY 4.0.

---

## Phase 9: Gameplay Gaps (done)
* **Short Rest / Long Rest:** restore hit points, Hit Dice, spell slots and rest-based class features in Python.
* **Story Summary & Active Quests:** summarize older turns in the background, so that long campaigns are remembered without sending every turn.
* **`/ooc` mode:** instructions to the Dungeon Master that no character says aloud.
* **Editing:** the latest answer can be reworded.
* **Avatars:** portraits for characters, uploaded or painted, shown in the chat bubbles and the party.
* **3D dice:** optional, and always landing on what Python rolled.
* **Ambient audio:** local loops that follow the ambience, from files the player adds.

---

## After v1.0
* **Combat HUD polish:** initiative order, whose turn it is, and marking the *Bloodied*. It needs monsters to be tracked, which have no sheets yet.
