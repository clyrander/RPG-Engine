# Roadmap

What RPG Engine can do today, and where it may go next. [README.md](README.md) explains how
to use it, and [ARCHITECTURE.md](ARCHITECTURE.md) how it is built.

One principle holds throughout: **Python and SQLite own the rules, the state and the math.
The LLM tells the story.**

The app is under active development, and the current version is **v0.4a**. Earlier releases were
numbered up to v1.1.3a. They are older, despite the higher numbers.

## Shipped in phases 0 to 9

| Phase | What it brought |
|---|---|
| 0: Foundation | Separate campaigns, sign-in with optional 2FA, database migrations, zip export and import |
| 1: Story | Structured replies in separate chat bubbles, and a fallback when a reply cannot be read |
| 2: Tavern UI | The tavern look for phones and desktops, coins, inventory and journal |
| 3: D&D 5e | Character sheets for levels 1 to 20, level-ups, and checks calculated by the app |
| 4: Scene images | Pictures from ComfyUI, OpenRouter or an OpenAI-compatible server |
| 5: Long campaigns | Undo and Regenerate, a combat strip and death saving throws |
| 6: Relationships | Characters who remember, and an optional mature content setting |
| 7: The world | A hex map for each campaign, with travel, weather, a clock, realms and rumors |
| 8: Onboarding | Wizards for setup and new campaigns, the logo and the license |
| 9: Gameplay gaps | Rests, portraits, quests, a rolling story summary, out-of-character instructions, editing the latest answer, 3D dice and ambient sound |

## Added after phase 9

- Species, personality, backstory, secrets and goals, and companions with a starting
  disposition who can be open to romance
- A skill counter, Point Buy and starting gold for new characters
- Portraits in full size, painted with fantasy light and a fitting background
- Ollama models unloaded before a local server makes a picture
- A secret notebook for the Dungeon Master: a main plot that waits for the player, side
  plots, threats that move on by themselves, and hidden facts

## Planned

These are plans, not promises, and there are no dates.

### Next up

- **Combat HUD polish:** initiative order, whose turn it is, and marking the *Bloodied*.
  This includes tracking monsters, which have no sheets or hit points in the app yet.
- **Swappable UI themes:** looks with subtle textures, such as Tavern, Modern and Sci-Fi.
- **Custom currencies:** names and values of coins chosen per campaign, instead of always
  platinum, gold, silver and copper.
- **Hex map SVG icons:** crisp monochrome SVG markers on hexes for villages, cities, forts,
  towers, ruins, dungeons and active quest pins.
- **Hidden party location:** the GM can toggle `position_known` off, for example when the
  party is captured, blindfolded or lost in fog. This hides the player marker and pauses
  fog-of-war reveals until the party reorients itself, with optional map and compass
  navigation rules.

- **Behind the screen:** read the plots and threats that are over, once a campaign has ended.

### Future: major features

- **Multiplayer:** shared campaigns, with several player accounts and a seat for each player.
  The app has a single admin account today, so this also needs permissions and turn-taking.
- **Discord integration:** a bot or webhooks for playing through Discord, or for keeping a
  channel in sync with the turns of a campaign.
