# Architecture

This file describes what is built: **Phases 0 to 9** and what was added after them. The
[roadmap](ROADMAP.md) sums up the phases and lists what is planned next.

## Principle

Python and SQLite own rules, state and math. The LLM only narrates and returns JSON that
Python validates and applies. It still chooses DCs, which dice a wound or a cure takes,
and the hit points, armor class and attacks of monsters, as they have no sheets.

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
| `app/data/srd_5e.json` | D&D 5e tables from the SRD 5.2.1 |
| `app/data/comfyui_sdxl.json` | The default ComfyUI workflow |
| `app/data/world.json` | Names, weather and events for generated worlds |
| `app/data/campaigns/` | Campaign blueprints shipped as presets |
| `templates/`, `static/` | Page shells and plain JavaScript using the API |
| `static/vendor/` | The 3D dice library, unchanged, with its licences |
| `static/audio/` | Sounds added by the player; ignored by git |

Playing a turn uses these services:

| Service | Responsibility |
|---|---|
| `turn_service` | Runs the turn and stores the result |
| `prompt_service` | Builds the prompts; no database or network access |
| `context_budget` | Estimates tokens and fits prompts into the model's context |
| `llm_service` | HTTP client for OpenAI-compatible APIs |
| `llm_parser` | Turns the raw reply into messages and state changes |
| `state_service` | Reads state, applies changes and player edits, takes and restores snapshots |
| `relationship_service` | Limits, stores and fades what characters feel |
| `party_service` | Calculates the party's checks; applies death saves, damage, spell slots and XP |
| `settings_service` | Provider settings and API keys |
| `log_service` | Markdown and JSON story logs |
| `rest_service` | What a Short or Long Rest gives back |
| `quest_service` | Stores quests and applies updates and edits |
| `memory_service` | Condenses older turns into the rolling summary |

The world uses these:

| Service | Responsibility |
|---|---|
| `hexgrid` | Distances, directions and areas of hexes |
| `world_generator` | Calculates terrain, realms, places, weather and routes from a seed |
| `world_atlas` | What is on the map of one world. All others ask it, never the generator |
| `world_layout` | Places what a blueprint has on the map, and chooses a seed that fits |
| `world_service` | Stores what is known, sets up worlds and applies player edits |
| `world_travel` | Applies a turn's travel, new places and time |
| `world_ticks` | Moves realms on and makes rumors |
| `world_brief` | Describes the surroundings for the prompt |

Scene images use these:

| Service | Responsibility |
|---|---|
| `illustration_service` | Makes the picture of a turn, from its text to the stored file |
| `image_service` | HTTP clients for OpenAI-compatible image APIs and ComfyUI |
| `image_style` | Combines the campaign's own style with the settings |
| `comfyui_workflow` | Checks workflows and fills in their placeholders |
| `scene_image_service` | Stores, finds and removes the files and their rows |
| `image_files` | Recognises PNG, JPEG and WebP by content |

Characters use these:

| Service | Responsibility |
|---|---|
| `rules_engine` | Pure calculations on the SRD tables, and dice |
| `character_service` | Stores, checks and edits sheets, and adds the calculated values |
| `level_service` | Shows and applies a level-up |
| `avatar_service` | Stores, paints and removes portraits |
| `names` | `name_key`, for matching names |

## Data

```text
data/
├── global.db              registry, admin, sessions, settings
├── campaigns/<slug>/      campaign.db and assets/, with pictures in assets/scenes/ and assets/avatars/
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
  `inventory_items`, `npcs`, `journal_entries`, `characters`, `scene_images`, `locked_images`,
  `relationships`, `relationship_events`, `quests`, `story_summaries`, `dm_notebook`, `combat`, `world` and the
  `world_*` tables. These tables
  are `STRICT`.
- Items, NPCs and characters are matched by `name_key`, folded in Python because SQLite's
  `NOCASE` ignores letters such as å, ä and ö.

## Turns

1. Reserve the campaign in memory. Another turn or a delete now gets a 409.
2. Save the turn as `pending` with ten d20 rolls.
3. Work out the death saves of the dying, so the LLM knows the results.
4. Call the LLM with no transaction open.
5. Calculate the party's dice checks from the sheets the LLM saw.
6. Save messages, snapshot, death saves and state changes in one transaction, and mark the
   turn `complete`. On any error it becomes `failed` and the state is unchanged.

- The browser chooses `client_turn_id`. Resending a completed one returns the stored
  turn, so changes apply once.
- Retrying a failed turn keeps its dice but gives it a new, latest `id`. Snapshots rely
  on turns completing in `id` order.
- A `pending` turn that nobody is working on was cut off by a crash or an export. It is
  reported as failed and can be retried.
- `turns.kind` is `play`, `ooc`, `short_rest` or `long_rest`. A retried or regenerated turn
  keeps its kind.
- `messages.dice` holds the dice behind a line by the app. They are never read from the
  LLM's reply.
- `turns.state_before` and `state_after` are the state around the turn without the
  journal, kept for the latest 20.

### Undo

- Undo deletes the latest completed turn, its messages and its journal entries, and rolls
  back the state in the same transaction. During a turn it gets a 409.
- Only the parts the turn changed are rolled back: coins, combat, ambience, items, people,
  characters, relationships and the parts of the world. Notes are always kept.
- If the player has since edited one of those parts, that whole part goes back too. This
  needs `discard_edits`; without it the answer is a 409 with the code
  `edits_would_be_lost`. `undo.warning` in `GET /state` has the same text in advance.
- Turns from before migration v4 have no `state_after`, so edits cannot be told apart.
  Undoing one rolls back every part and always needs `discard_edits`.
- Snapshots from before migration v3 have no `characters`. Rolling back to one leaves the
  sheets alone. Those from before v7 have no `relationships`, which are then made from
  the dispositions in the snapshot, exactly as the migration made them.
- Turns are undone by `client_turn_id`, because SQLite reuses the `id` of a deleted last
  turn. A repeated request then gets a 404 instead of undoing a newer turn.

### Editing

- `PATCH /turns/{client_turn_id}` rewords the latest completed turn. State and dice stay as
  they are, and `messages.edited` makes Undo and Regenerate ask before losing the new text.
- Earlier turns cannot be edited, as they may already be in the summary.

### Out of character

- An `ooc` turn is an instruction or question to the Dungeon Master. It is labelled in the
  prompt, the logs and later summaries. It makes no death saves and takes no time, unless
  the reply reports `hours_passed`.

### Rests

- A rest is a turn, so it is part of the story and can be undone. `turns.rest` keeps the
  choices and the rolled Hit Dice, so neither a retry nor Regenerate rerolls them.
- A quiet rest calls no LLM, and has neither `model` nor `parse_status`. When the scene is
  played, the Dungeon Master sees the sheets as they are after the rest.
- The clock moves 1 or 8 hours, whatever the reply says, and travel is ignored.
- The party cannot rest in combat or while someone is dying. NPCs do not rest. The SRD's
  limit of one Long Rest per day is left to the player.

### Regenerate

- Regenerate undoes the latest completed turn by the rules above and plays its text again
  with the same dice, so it is no way to reroll them.
- The path names the old turn and the body has the `client_turn_id` of the new one. The
  old turn is replaced by a `pending` one in a single transaction, before the LLM is
  called. Missing LLM settings are reported before that and leave the old turn alone.
- **Consequence:** if the LLM fails, the old answer is already gone. The new turn is then
  an ordinary failed one, retried with `POST /turns` or by resending the request.
- Resending a finished request returns the new turn. While it is being played, it gets a
  409.

## Memory

- The prompt has the summary of the older story and then the turns after it, word for word.
- After a turn, a background task checks whether the turns since the last summary pass
  `SUMMARIZE_AT` characters or `SUMMARIZE_AT_TURNS`. It then adds the older ones to a new
  summary. **Consequence:** these limits must stay below `MAX_HISTORY` and `HISTORY_TURNS`,
  or turns would leave the prompt before they are in a summary.
- The request for a summary also lists the Dungeon Master's journal entries and the major
  relationship events from the turns it adds, so that they are not lost. In a small context
  this list is cut first, as the turns tell of the same events. Notes by the player are never
  in it. That the summary keeps them is only an instruction to the model.
- With `context_tokens` set, `history_limit()` gives that history a quarter of the prompt, and
  the limits in characters shrink with it, as does the `has_gap` check before planning.
- `context_budget.fit()` then shrinks the parts of a prompt in a fixed order until it fits.
  Rules are not parts, so they always stay, except that the secret notebook and its rules are
  one part. **Consequence:** the notebook must stay ahead of the story in that order, or the
  warning that a prompt is too large would tell its size.
- If the notebook was left out, the turn does not move it on either.
- A summary or plan that was cut off is thrown away, as its end is missing.
- A summary belongs to the last turn it covers and is deleted with it, so undoing past that
  point brings back the one before.
- It is dropped if its turn was undone or the player edited the old summary meanwhile. If
  the LLM fails, the next turn tries again.
- Quests are not part of the summary. The Dungeon Master reports `quest_updates` in each
  reply, and they are a part of the state like any other.

## The secret notebook

`dm_notebook` holds one JSON document with the main plot, side plots, threats and facts that
the player does not know.

| File | Responsibility |
|---|---|
| `schemas/notebook.py` | The notebook as stored, planned and updated by a reply |
| `plot_service` | Asks the LLM for the plan, once per campaign |
| `notebook_service` | Stores it, chooses leads and moves threats on |
| `notebook_brief` | Describes what one turn may need of it |
| `story_acts` | How the story moves through the acts of a blueprint |

- The plan is made before the first turn in character, with a request of its own. It is saved
  before that turn's snapshot, so undoing the turn keeps it. If it fails, the turn is played
  without one, and the next try comes after `RETRY_TURNS` more turns.
- In a campaign under way, the plan is made from the summary, the turns after it, quests, the
  journal, people and relationships. What the story has settled becomes `established` facts.
  After `STORY_TURNS` turns, a plan without any is refused. While turns are missing from both
  the summary and the history, planning waits for the summary to catch up.
- The main plot has no clock. A discovery only counts in order, one each turn.
- The prompt has the truth, the next discovery, side plots taken on or offered, the active
  threat's signs so far and facts about those in the scene. It never has the whole plan.
- A lead is offered at most every `HOOK_PAUSE` turns, and each one `MAX_OFFERS` times. None is
  offered in combat, during a rest or with `MAX_OPEN` side plots open.
- One threat is active at a time. It takes at most one step a turn, by days of the world, or
  by turns without a world. It stands still in combat.
- Turns out of character neither see nor change the notebook.
- **Consequence:** the notebook must never be added to a response model, a log or the prompts
  for summaries and pictures. `tests/test_notebook.py` looks for a secret in all of them.
- `dm_notebook` is the last key of a reply. If the reply cannot be read, everything from that
  key on is cut before the rest is shown, and the turn fails if nothing is left.
- It is a part of the state like any other for Undo, but never causes a warning, as the
  player cannot have edited it.
- That the story does not give secrets away is only an instruction to the Dungeon Master.

### Acts

Only a main plot written by the author has acts. One planned by the Dungeon Master ignores them.

- The notebook's `act` has the number of the act, the status of its milestones and whether it has
  escalated. The texts are read from the bible, so Undo reverses the progress and the bible never
  changes. An import checks that the two fit.
- The Dungeon Master reports `milestones` as reached or failed, by their numbers in the current
  act. Python ignores any others, and one that is settled never reopens.
- An act ends when all its milestones are settled, or without any, when every discovery up to and
  including its own is known. At most one act ends each turn.
- Discoveries of later acts wait for their act, and the endings for the last one. Those left
  behind can still be made, and come first. **Consequence:** the main plot stands still if a
  milestone is never reported. Open ones are shown every turn, and can be reported late.
- `if_failed` and the escalation's effect are not in the prompt until they happen. Each then
  becomes an `established` fact, which the Dungeon Master sees from the next turn.
- An act escalates at most once, and no longer once it has ended.
- A campaign from before acts were followed begins in the act of its latest discovery.
- `ACT_RULES` follow the notebook's rules only if there are acts. That waiting is no failure, and
  that nobody is pushed toward a milestone, are only instructions.

## Campaign blueprints

A blueprint is a portable JSON file that a new campaign can be made from. The New Campaign
wizard makes every campaign from one, also a blank one; see [Wizards](#wizards).

| File | Responsibility |
|---|---|
| `schemas/blueprint.py` | The format, version 1, with its limits |
| `blueprint_check` | Whether the parts fit together: errors and warnings |
| `blueprint_service` | Presets, checking a file and making a campaign |
| `bible_service` | The blueprint as kept in the campaign's database |
| `bible_brief` | Describes what a prompt may need of it |
| `app/data/campaigns/*.json` | The presets. The name of the file is the id |

- Hand-written text is refused if it is too long, never cut. **Consequence:** the limits of the
  story must not exceed those in `schemas/notebook.py`, which shortens what it reads.
- Parts refer to each other by name, matched with `name_key`. A missing name is a warning.
  Duplicates, circles and plots without the texts the notebook needs are errors, which only
  keep a campaign from being made, so an unfinished draft can still be checked.
- `spoiler` marks an issue that tells something hidden.
- `apply()` makes new campaigns only, through `campaign_service.create()`, so a failure leaves
  nothing behind. Known people, their feelings and known quests go to their own tables. The main
  plot, hidden quests and clocks go to the secret notebook.
- With a main plot, no plan is made before the first turn. Without one, the plan is added to the
  side plots and threats that the author wrote.
- The whole blueprint is kept in `campaign_meta` under `bible`. It never changes during play, so
  it is not in the snapshots. Zip files include it, and an import checks it.
- **Consequence:** the bible is full of secrets, so the rules for the notebook apply to it too.
  A preset is sent whole, as it is meant to be edited.
- `nsfw` and `explicit` need `confirm_mature`, as a file must not decide this.

### Drafting

`POST /api/blueprints/generate` lets the Dungeon Master's model write parts of a blueprint. It
stores nothing: the draft is sent with the request, and only the sections asked for come back.

| File | Responsibility |
|---|---|
| `draft_forms` | The fields that can be drafted, as shown to the LLM and as read from its reply |
| `draft_prompt` | Builds the prompt |
| `draft_reply` | Makes the reply valid and adds it to the blueprint |
| `draft_service` | Checks the request, asks the LLM and returns the sections |

- `generate` fills what is empty, `expand` also adds entries, and `regenerate` replaces. With
  `entry`, such as `npcs.2`, only that entry is replaced. It keeps its name and whether it is
  known, as other parts refer to it.
- Lines, veils, the rating, the ruleset, house rules, limits, the seed and the style of pictures
  are the player's own choices, so they are never drafted. Nor is the exact place `map.at`, which
  is meant for imported maps.
- A place that is on the map already is never moved, in any mode. If the LLM measures places from
  each other in a circle, its own are taken off the map. Without a world, it places nothing.
- **Consequence:** a field that comes into use has to be added to `draft_forms.FORMS`.
  `tests/test_draft_forms.py` compares it with the schema.
- The author's text is never cut, but the LLM's is shortened after a sentence or a word. An
  entry that cannot be read, or would keep a campaign from being made, is left out by itself.
- Boundaries, the rating and `CONTENT_LIMITS` are never cut. If they do not fit the context, the
  request is refused before anything is billed.
- `nsfw` and `explicit` need `confirm_mature` here too.
- A reply that was cut off is thrown away. **Consequence:** neither logs nor errors may repeat
  any of a draft, as it is full of secrets.

### In the prompts

`bible_brief` chooses what the prompts get:

| Layer | Contents | Where |
|---|---|---|
| Core | Tone, house rules, the setting in short | System message, every turn |
| Boundaries | Lines and veils | System message, every turn. Never cut |
| Scene | Places, people, factions and eras that matter now | User message |
| Secrets | Hidden agendas, motives, and whatever the player has not met | User message, with `SCENE_SECRET_RULES` |

- A scene is judged by the player's text and the last two turns, never by secrets. The location
  whose full name the story mentioned last counts as where the party is, and at first that is
  the start. **Limit:** a place that is only talked about can be taken for it.
- Someone is met if they are known in the bible or in `npcs`. A place is known if the bible says
  so or it is on the map. Until then, everything about them is secret.
- Out of character there are no secrets, as for the notebook. That the story keeps them is only
  an instruction to the Dungeon Master.
- The planner gets the whole bible in short, secrets too. Pictures get only the boundaries, the
  tone and style, and what the people and places that the player knows look like.
- The rumors of a place in the scene come with it, and what is behind them is secret. Those of a
  hidden place are left out until it is found. How rumors and encounters come up on the map is
  under [Anchored worlds](#anchored-worlds).

## Scene images

1. Check the settings and reserve the turn's picture in memory. A second request gets a
   409 with the code `image_in_progress`. Then wait in `illustration_service.in_turn()`.
2. The prompt translator turns the scene into an English prompt. It gets the turn, some of
   the one before it, and the `visual_prompt` of the characters present.
3. `image_service` makes the picture, with the player's prefix before the prompt.
4. Write the file, then save its row in a transaction that checks the turn still exists.

- A picture is always a request of its own, after the turn is saved, so it can never fail
  or delay a turn. In automatic mode the page sends that request.
- Scenes and portraits share one queue in memory, for all campaigns, and are made one at a time
  in the order they were asked for. It is not an `asyncio.Lock`, as the endpoints run in threads,
  and a `threading.Lock` would not keep the order. **Limit:** turns, summaries and plans do not
  wait in it, so the LLM can still be asked for those meanwhile.
- The campaign is not reserved, so the player can go on playing, undo the turn or delete
  the campaign. The picture is then dropped, though it may have been billed.
- A turn has at most one picture. The old one is kept until its replacement is saved.
- Undo and Regenerate remove the row in their transaction and the file after the commit.
  **Consequence:** a crash can leave a file without a row, never the reverse. Startup
  removes such files, but only those with a name the app made.
- Files are named at random, because SQLite reuses turn ids. A new picture has a new
  address, so browsers may cache them forever.
- The player's own character always counts as present. Others do if the turn has their name
  or a part of it with at least four letters.
- A character can have a LoRA: a file, a trigger word and a weight. Only the player sets them,
  and undo leaves them alone. If someone in the picture has one, the translator is asked for
  JSON with the count, the rating, the scene and an action for each person, who it names by
  label. A line of tags is still accepted, but broken JSON is an error.
- `image_cast.resolve()` maps the labels to sheets, so the translator never sees a file name.
  `flatten()` makes one line of it, with each person's looks before their action. Those whose
  LoRA is loaded get its trigger word and up to 120 characters of their appearance, so hair
  and eyes are less likely to end up on someone else. Everyone else gets up to 300. What
  follows "Usually wears:" is left out. The text is added as it is, past the translator and its
  content rules. A rating above `general` only counts in campaigns for adults.
- A turn often ends on one person, and small translators then drop the others. With two or more
  appearances, the request names them as the active cast. The structured reply also has `absent`,
  for those only talked about or elsewhere. If two or more are there and someone is neither
  shown nor absent, the translator is asked once more. The better reply is used, with a `note`
  if people are still missing. Python never adds a person itself, as the translator decides what
  the rating and age limits allow them to be shown doing. **Limits:** the second request may be
  billed, and it needs the structured reply, so someone in the cast must have a LoRA.
- Someone is only talked about if the name is in what is said, but not in the player's text
  outside quotes, narration, a speaker or an action, in this turn or the one before. The
  translator is told so, and `without_talked_of()` removes them from a structured reply and
  counts again. **Limit:** speech without quotes counts as being there, and someone who has
  been silent and unnamed for both turns is left out.
- In a bath, told by words outside what is said, the translator does not get "Usually wears:".
  `without_gear()` takes coats, armor and weapons off the clothing of the cast in a bath, and of
  those whose action is in or on a bed, unless this turn tells of that kind outside quotes.
  Empty clothing becomes `clothed`, so Python never undresses anyone. **Limits:** gear that is
  told to lie somewhere is kept too, narration about an earlier bath counts, and it needs the
  structured reply.
- A `questionable` or `explicit` structured reply becomes `sensitive` if everyone has clothing
  and no word tells of nudity, undress, bed, bath, genitals or a sexual act. Python never
  raises a rating. **Limit:** an act in unknown words is lowered too.
- OOC notes in a turn, such as `[OOC: ...]`, are removed before the prompt translator sees the
  scene and before people are looked for in it.
- With `RPG_LOG_LEVEL=DEBUG`, the log has the translator's user message, its raw replies, any
  retry for people left out, a lowered rating, the note, and the prompts, seed, size and areas
  sent to ComfyUI.
- ComfyUI's list of LoRAs is read only when someone in the cast has one. A missing file gives
  the answer a `note`. `add_loras()` chains up to six `LoraLoader` nodes after the checkpoint
  loader, in the player's own workflow too if it has exactly one `CheckpointLoaderSimple` whose
  model and CLIP are used. With two or more, each weight is multiplied by 0.75 to reduce bleed.
  **Limit:** other image servers load none.
- With two or three people in a structured reply, ComfyUI gets regional prompts instead of the
  one line. The prompt for the whole picture has the prefix, count, rating and setting. Each
  person's trigger word, looks, clothing and action are in an area of their own, made with the
  built-in `ConditioningSetArea` and `ConditioningCombine`. Each area starts with `1girl` or
  `1boy` if the label or appearance makes that clear. Two are side by side, or above each other
  if their actions tell, such as riding and lying, meeting thrusts and thrusting up, or a
  cowgirl pose. Three are in columns that barely overlap, so that bodies stay apart. For them
  an upright size is turned on its side, and a square one becomes 1216x832. With three or more,
  `wide shot` is added unless the crop is tight. Regional pictures also get a negative prompt
  against collages and copies of a person. The stored prompt is still the one line.
- Two get the one line instead where their bodies merged in the overlap of the areas: when they
  touch in a `questionable` or `explicit` picture, in a tight crop such as `close-up` or
  `upper body`, and at any rating when they kiss, embrace or lie on each other without a pose
  that puts one above. **Limit:** this is told from known words, and hair, outfits and LoRA
  features can mix more without areas.
- A count such as `1dwarf` or `5people` becomes `1girl`, `1boy` or `1other`, with the kind as a tag of its
  own, so each area starts with a count that the image model knows.
- In an area, `strip_partner()` removes who an action is done with, as in `against female` or
  `riding male`, so the other's features do not end up there. **Limit:** only known verbs and
  prepositions, at the end of a tag or before a few words, such as `and`, `down` or `over`.
- With four to six, the picture is made in two steps, in one workflow. First the whole of it,
  whatever size is set: four or five in one row at 1536x896, and six in a 3x2 grid at
  1344x1024, with
  no LoRA or trigger word. Then each area in turn is cut out, scaled to about the pixels of
  768x768, painted again with a denoise of 0.55 and only that person's LoRA at full weight, and
  blended back with a feathered mask. Only built-in nodes are used: `ImageCrop`, `ImageScale`,
  `VAEEncode`, `KSampler`, `VAEDecode`, `SolidMask`, `FeatherMask` and `ImageCompositeMasked`.
  The constants are in `comfyui_workflow`. The workflow must also have a single `KSampler` and
  a `VAEDecode` of it, and support LoRAs. Otherwise, and with seven or more, it gets the one
  line. **Limits:** ComfyUI may take ten minutes instead of five. A person who the first step
  puts outside their area can be painted with someone else's features. The larger size needs
  more graphics memory. As above, this needs someone in the cast to have a LoRA.
- This needs a workflow where one `CLIPTextEncode` has `%prompt%`, is used only as a `positive`
  input, and the size comes from `%width%` and `%height%`. Others get the one line.
  **Limit:** with two or three, only the text is kept apart. Every LoRA still changes the whole picture, so their
  features can still mix, and an area may get a body of its own.
- A portrait loads the character's LoRA at its full weight, after the same checks. The trigger
  word and up to 120 characters of the appearance are put before the translator's tags. The
  translator still gets the whole appearance and replies with a line of tags. Without a usable
  LoRA or a trigger word, the prompt is the translator's alone.
- `clean_prompt()` removes what small models add, such as `<think>` blocks. `normalize_tags()`
  then drops empty and repeated tags, but never splits a weight such as `(fog, mist:1.2)`.
- `image_cast.sanitize()` removes labels that got through, such as `female A/B`, and a few
  phrases that show nothing, such as `matching her rhythm` or `reacts`, with the rest of their
  tag. Tags that are only `none` or `n/a` are dropped, and so are the translator's tags with å,
  ä, ö or a few Swedish words, after known words such as `marmor` are swapped for English. Sheets and trigger words only lose labels.
- In an empty or deserted place, crowd tags are dropped. In a closed or secret one, only filler
  such as `diverse crowd` is, so that the people the story puts there stay. With people in a
  structured reply, `empty room` then becomes `room`, as the image model would draw nobody.
- `image_terms` replaces the names of characters and known people with labels such as `woman A`,
  and common Swedish clothes and a few other words with English tags, before the translator sees
  them. **Limit:** other
  names, and single names in lowercase, are only kept out by an instruction to the translator.

### Style

- `style_profile` in the bible goes on top of the settings: tags are added after the player's own,
  and other values replace them. As the bible never changes, neither does the style.
- A blueprint can come from anyone, so its `checkpoint` only counts for ComfyUI. On other servers
  it could choose a model that costs more.
- ComfyUI's list of models is read before the prompt is written. If the checkpoint is missing, the
  model in Settings is used and the answer has a `note`. It is not stored.
- The positive tags go past the rules for the translator. **Consequence:** if the blueprint is
  rated for adults and the campaign is not, they and the checkpoint are left out.
- `rating_tags` never adds a tag for adults, as it would sexualize scenes that are not sexual.
  The translator adds a tag such as `rating:general` for each picture instead. **Limit:** that
  it stays within the content rating and the age limit is only an instruction.
- `bible_brief.looks()` gives the translator the visual tags and ages of people named in the turn,
  and the tags of places whose whole name is. Whoever the player has not met, and hidden places,
  are left out even if the story names them. A sheet with an appearance comes first.
- The background and light of a portrait follow the tone and the positive tags. Only without both
  are they dark fantasy with a warm glow. `build_portrait_prompt()` asks for them, so sheets need
  no background, which would follow the character into scenes. Translator instructions written by
  the player are sent as they are.

### Image servers

- `openrouter` and `custom` use `POST /images/generations`. A link in the reply is only
  followed to the configured server, or a reply could make the app request any address.
- `comfyui` posts the workflow to `/prompt`, polls `/history/{prompt_id}` and fetches the
  file from `/view`. A saved image is preferred to a preview. After five minutes, or ten
  for a picture in two steps, it gives
  up and removes the workflow from the queue, but never stops one that is running.
- Placeholders are filled in after the workflow is parsed, so a prompt cannot change its
  structure. One that is a whole value keeps its type, as the seed must be a number.
- Nothing is retried, as a picture may have been billed already. Replies are limited in
  size, and only PNG, JPEG and WebP are accepted, recognised by content.

## State and player edits

- `GET /state` returns everything around the story except the journal, which can be long
  and is paged. The page fetches it on load, after each turn or undo and after edits to
  coins, items or characters. It is not part of the turn response, so resending a turn
  still returns the same answer.
- Coins are stored as one number, `total_cp`. Python splits it into pp, gp, sp and cp and
  builds the badge text.
- Edits go through `campaign_service.editing()`, which holds the lock that deleting a
  campaign needs. They are allowed during a turn: the turn's changes are applied to the
  state as it is when the answer arrives.
- A journal entry without a `turn_id` is a player's note. Notes can be edited and are
  kept out of the prompt; entries by the Dungeon Master are read-only.
  **Consequence:** deleting a turn sets `turn_id` to null, so code that deletes a
  completed turn must delete its journal entries first, or they become notes.
- `npcs` holds the names and notes of people met and is read-only. `characters` holds
  sheets, also for characters with the role `npc`, and `relationships` holds feelings.

## Relationships

- A relationship is what one character feels about another, or about the party if
  `target_key` is empty. With one player character, their name and the party are the same.
- The score is `bond + mood`, from -10 to 10. The bond lasts and is changed by major events
  and by the player. The mood, at most 4 either way, is changed by minor events and moves
  one point toward 0 every ten completed turns.
- Fading is calculated when a relationship is read, from the number of completed turns.
  Undo therefore reverses it, and turns without events write nothing.
- One turn changes a relationship by at most 2 for minor events and 4 for major ones, and
  by at most 4 in all. The limits are on the sum, so repeating an update adds nothing.
- Major memories stay until the player deletes them or the turn is undone. The latest three
  minor ones are kept, and shown for 20 turns.
- The Dungeon Master cannot change what a player character feels, but the player can.
- Names are matched by `name_key` instead of foreign keys, as people without a sheet have
  feelings too and a rollback replaces whole tables. **Consequence:** code that renames a
  character must call `relationship_service.rename()`.
- The prompt has details only for party members and people named in the player's text or
  the last two turns. Everyone else met is listed with one word, so nobody who returns is
  treated as a stranger.
- `npcs.disposition` is no longer used. Migration v7 copied it, divided by ten.

## World

- The world follows from `world.seed`. `world_generator` calculates terrain, realms, places
  and weather for any hex, and `hexgrid` does the geometry. Neither uses the database.
- `world_service.read_atlas()` gives the `Atlas` of a campaign, which the map, travel, ticks and
  prompts all use. **Consequence:** a service that calls the generator's map functions with a seed
  could show another map than the rest, so `tests/test_world_atlas.py` fails if one does. The
  generator's numbers and tables may be used directly.
- The prompts get the atlas read together with the state. Without one, `world_brief` raises an
  error instead of making its own from the seed.
- Hexes are pointy-top with axial coordinates `(q, r)`, 6 miles across, up to 10,000 from
  the origin. No neighbour lies straight north or south, so going there zigzags.
- **Consequence:** changing the generator or `app/data/world.json` redraws existing maps.
  `tests/test_world_generator.py` holds checksums of what it makes. A new version must live
  beside the old one, chosen by `world.generator_version`. The event texts may change.
- Only visited hexes are stored. Their neighbours count as seen and are calculated when
  read. Places and realms are stored when found, so that they can be renamed. That is also
  when repeated adjectives and realm goals are swapped for the least used ones.
- `world_hexes.turn_id` makes undoing a turn forget the hexes it discovered. It is null for
  those the player moved the party to.
- The previews and `set_up()` choose the world with the same function, `_choose_world()`, so a
  new campaign gets the world that was previewed. A preview stores nothing. It has terrain and the
  author's known places, as generated places and realms are for the party to find.
- A seed chosen by the player is never swapped for another. If it lacks the wanted terrain
  near the origin, the answer is a 409 that says so.
- New campaigns get a world unless the player declines. Migration v8 gives older ones a
  seed but leaves it off, as made-up realms could contradict their story. While it is off,
  nothing about it is in the prompt or the snapshots, and world changes are ignored.
- `world_travel` applies `travel`, `new_landmarks` and `hours_passed`. The LLM names a place
  or a direction, and Python finds the way, its time and what stops the party. If the
  player moved the party during the turn, that move stands.
- A turn takes the longer of the travel and the reported time, or 10 minutes. Travel over
  8 hours includes nights.
- `world_ticks` runs in the transaction that saves the turn: once per new day, at most the
  last seven, or after 15 turns without one. Events depend on the seed, the tick's number
  and what is known, so regenerating the same changes gives the same events.
- `world_brief` tells the Dungeon Master about the hex, its realm, up to eight places and
  five rumors nearby, in at most 3,000 characters. Up to four other known places are added
  if they were just mentioned, without distance or direction, as those would tell where the
  party is.
- People, items and places named in the player's text or the last two turns are the last to
  be cut from their lists. **Consequence:** `_mention()` must only be given text the player
  has seen, never the notebook, or secrets would decide what is recalled.
- Undo treats position, time, places, realms, rumors and journeys as separate parts. A snapshot
  without a world, or from another seed, leaves the world alone.

### Anchored worlds

A blueprint with `map` on any location makes a world with `generator_version` 2. Its atlas is an
`AnchoredAtlas`, with a `Layout` on top of the seed's land.

- The start is where it would be without the blueprint. Everything else is measured from there or
  from another place, and never moved. `at` comes before direction and distance. A region without
  a position is around the start, and any other place without one is left off the map.
- What decides the land at a place, in order: its own `terrain`, what its `kind` needs, the region
  it is in, the seed. `start.terrain` comes after the first two. Its region is the nearest parent
  with a terrain, also beyond that region's radius, and then the smallest one that covers the hex.
- A region of coast keeps the seed's water, as it needs a sea. A harbor without water gets one
  hex of it. Apart from that, only the seed's land right beside a place is changed.
- Without a seed, up to `MAX_SEEDS` are tried for at most `SEARCH_SECONDS`, and the one whose land
  had to be changed the least is kept. A given seed is never swapped. Terrain that it lacks is
  made instead, so there is no 409 as for other worlds.
- The layout is in `campaign_meta` under `world_layout`. It never changes during play, so it is not
  in the snapshots. An import checks it, and that only version 2 has one.
- **Consequence:** it names hidden places, so the rules for the bible apply to it too.
- **Consequence:** changing `AnchoredAtlas` redraws existing maps, so `tests/test_world_layout.py`
  holds checksums. `world_layout` can change, as its result is stored.
- Known places are on the map from the start with the source `generated`, so they can be renamed
  but not deleted. Another world, or one turned on later, is an ordinary one without them.
- `POST /api/blueprints/map` previews it. The map grows up to `MAX_PREVIEW_RADIUS` to show known
  places. Hidden ones are only named in warnings marked `spoiler`, which the wizard counts while
  spoilers are off. The land that was made for them is shown.
- `world_layout.review()` warns about places left off the map, in the same hex by accident, without
  the land they need or beyond their region's radius. **Consequence:** a warning that tells of
  something hidden needs `spoiler`, also if it is about a known place.
- A hidden place appears when the party enters its hex or passes beside it, or when the Dungeon
  Master names it in `travel` or `new_landmarks`. It is always put where the author has it. What was
  beside the party when it set out stays hidden, or leaving town would give it away. Turns out of
  character reveal nothing, as the player could be guessing.
- `world_landmarks.origin` is the name in the blueprint. It keeps a renamed place from being found
  twice, and ties it to the bible. It is not in the API.
- A known region is the realm of the land it covers, and the smallest one wins. Its cell is
  `(AUTHORED_CELL, its number in the layout)`. It gets no goal and no relations, as those could
  contradict the author. Realms outside are generated. Layouts from before this have no `realm` in
  their regions, so existing maps keep their realms.
- `world_authored` picks rumors and encounters. A rumor by the author is heard where the party
  arrives for the first time, and about half of the later news at the author's places is by them.
- An encounter is rolled after each journey, with `ENCOUNTER_CHANCE`, from the places the party
  knows in its hex, what they are inside and the regions there. The roll depends on the seed and the
  number of the journey, so Regenerate cannot change it, though another destination has other
  encounters.
- The encounter waits in `world_journeys` and is told in the next ordinary turn, not during a rest,
  a fight or out of character. If it does not fit the prompt, it goes on waiting. It is a part of
  the state for Undo and as secret as the notebook, so it never causes a warning.

## Content rating

- `campaigns.content_rating` in `global.db` is `general` unless the player chooses another. It
  selects the rules in `prompt_service` for the Dungeon Master and the prompt translator:

  | Rating | Allows |
  |---|---|
  | `general` | PG-13 |
  | `sensitive` | Also dark themes and strong language, without gore or nudity |
  | `nsfw` | Also graphic violence and nudity. Sex fades to black |
  | `explicit` | Also sexual content between adults |

- The last two are for adults, which the API shows as `mature`. Migration v3 made `explicit` of
  campaigns with mature content on, as that is what it allowed.
- `CONTENT_LIMITS` is sent with every rating: nothing sexual about anyone under 18 or of
  unclear age, and no depicted sexual violence.
- Unwanted terms are added to the negative prompt, which only ComfyUI uses. The rules are
  instructions, so how well they are followed depends on the model.
- An import with a rating for adults becomes `general`, as an archive must not decide this. The
  response says so in `mature_turned_off`. `mature` in the manifest is for older versions of the
  app, and archives made by them have nothing else.

## Characters and rules

- The rules are D&D 5e from the SRD 5.2.1 (2024). Its licence requires the attribution in
  `README.md` and `srd_5e.json`. Two spells missing from the SRD's class lists were added
  from the spells' own descriptions: Phantasmal Force and Mind Spike.
- Only what cannot be calculated is stored. Modifiers, proficiency bonus, spell slots and
  save DCs are added by `character_service.to_out()`, and slots are stored as used.
- Every sheet read from a database is validated by `schemas/character.py`. **Consequence:**
  making that model stricter can make existing campaigns unreadable.
- Class and level cannot be edited, because the rest of the sheet follows from them. Hit
  points and features change by the difference, so the player's own changes are kept.
- An empty armor class on a new character becomes the unarmored value. After that it is
  an ordinary number, as armor is not modelled.
- Features and feats are names without automatic effects, apart from ability scores.
  Subclasses, feats and spells outside the SRD are allowed.
- A level-up names its target level, so sending it twice returns a 409. Without enough
  XP it is a milestone, which raises XP to the new level's threshold.
- `uses` in `srd_5e.json` says how often a feature can be used and what a Short Rest gives
  back. Only the used ones are stored, like spell slots. Pools such as Lay On Hands count
  points. The Dungeon Master reports `features_used`; other features are not counted.
- What the app enforces, and what is only an instruction to the LLM:

  | Rule | Status | Tests in `tests/` |
  |---|---|---|
  | Modifiers and results of the party's checks | Enforced, if the reply has a `check` | `test_party.py` |
  | The story follows those results | One correction, then a label | `test_correction.py` |
  | Damage, healing and temporary hit points of the party | Enforced; the LLM chooses the dice | `test_party.py` |
  | Death saves | Enforced | `test_death_saves.py` |
  | Spell slots and limited features | Counted; the story can still use one that is spent | `test_party.py`, `test_feature_uses.py` |
  | Rests | Enforced, except one Long Rest per day | `test_rests.py` |
  | XP and level-ups | Enforced, with a limit per turn | `test_party_prompt.py`, `test_level_up.py` |
  | Coins and items | Never below 0; a shortage is told, but what was bought is kept | `test_state.py` |
  | DCs, and which checks are made | Instruction | none |
  | Initiative, turn order, and monsters' hit points and defeat | Enforced in the state; that the story follows is an instruction | `test_combat.py`, `test_combat_flow.py` |
  | Attacks of monsters | Instruction | none |
  | Conditions, concentration, actions per turn | Not tracked | none |
- Multiclassing is not supported.
- Before the first completed turn, each new player character adds `STARTING_CP` to the purse.

### Profiles

- `PROFILE_FIELDS` say who a character is: species, languages, backstory, personality,
  secrets, starting disposition and whether a companion is open to romance.
- They are sent in the system message, which stays the same between turns so that providers
  can cache it. **Consequence:** `_profiles()` in `prompt_service` must never use anything
  that a turn changes.
- Only the player changes them, so Undo leaves them alone, like portraits.
- Species traits are names without automatic effects, and species outside the SRD are
  allowed. In the SRD, languages are chosen rather than given by the species, so those in
  `srd_5e.json` are only suggestions.
- A companion's starting disposition sets their first relationship score. Once a turn has
  been played, it no longer changes a score that exists.
- The prompt translator gets the species, but never the backstory or the secrets.

### Portraits

- `avatar_path` names a file in `assets/avatars/`. As with scene images, a crash can only
  leave a file too many, which startup removes. An import forgets portraits without a file.
- Undo leaves portraits alone, as the file of an earlier one is already gone.
- The browser crops uploads to 512 pixels, which keeps them below the limit for request
  bodies and drops the photo's metadata. The server only checks the size and signature.
- Painting uses the image settings, the content rating and the campaign's [style](#style). The
  size is square unless the style has another.

### Death saves

- Only the two counters are stored. The `condition` follows from them and the hit points:
  `up`, `dying`, `stable` or `dead`, and `down` for the role `npc`, which makes no saves.
- Everyone dying when a turn starts makes one save in it, also outside combat and whatever
  the player writes. Someone who goes down during a turn makes the first one in the next.
- The rolls are the last ones in the turn's dice and are left out of the prompt. Regenerate
  and retries keep the dice, so a save cannot be rerolled.
- The save is worked out before the LLM is called and applied when the answer is saved,
  even if the answer is unreadable. If the player has edited the sheet meanwhile, the save
  uses the new values, or is dropped if the character is no longer dying.
- Damage at 0 hit points is a failure, or two if the LLM marks it `critical`. The dead
  cannot be healed or stabilized by the LLM; the player brings them back on the sheet.
- The counters are reset above 0 hit points. A `CHECK` in the database refuses anything
  else, so code that changes `hp_current` must reset them.

### Fights

- `combat` holds one JSON document: the round, whose turn it is and the combatants. Monsters
  only exist there. Party members are named by id, so their hit points stay on the sheet.
- Bloodied is half the hit points or fewer, but above 0. It and defeat are calculated when
  read, never stored, and never taken from the story.
- The LLM lists `enemies` with hit points and an initiative bonus, and the app rolls. Wounds
  are `hp_changes`, matched with sheets first and then with enemies. A target that is
  unknown or unclear changes nothing, and a line in the turn says so.
- One reply plays the turns from whoever is up, through the next player character, to the one
  after that. `plan_exchange()` tells the LLM which, and `advance()` moves on when the reply is
  saved. Turns out of character and replies without readable changes do not move the fight on.
- `COMBAT_RULES` follow the turn order in the user message, because the system message has to
  stay the same between turns for providers to cache it.
- If the player moves the turn or ends the fight while the LLM is answering, that stands.
- The fight ends when no enemy can act, unless others join in the same reply.
- For Undo, `in_combat` and `combat` are one part. **Consequence:** they must be written and
  compared together, or a fight could come back without its flag.
- The player never gets an enemy's hit points or armor class, only `status`. Damage is shown.
- Initiative and damage are rolled after a correction, so it cannot reroll them. Regenerate
  does. As damage is rolled after the story is written, no check finds a story that kills
  an enemy too early.
- Deleting a character also removes them from the fight, because SQLite reuses the id.

## Wizards

| File in `static/js/` | Responsibility |
|---|---|
| `setup.js` | The setup wizard at `/setup`: account, two-factor authentication and summary |
| `setupproviders.js` | Its steps for the LLM and scene images |
| `newcampaign.js` | The New Campaign wizard at `/campaigns/new` |
| `campaignstart.js` | Its first step: blank, preset or file. Also exports the draft |
| `draft.js` | The blueprint being written: storage, spoilers and renaming |
| `blueprintfields.json` | Labels, limits, references and marks of every field |
| `blueprintform.js` | Makes the sections of the Review step from that table |
| `blueprintissues.js` | Checks the draft and shows errors and warnings by field |
| `draftai.js` | Lets the LLM write the draft or parts of it, with Cancel and Undo |
| `worldpreview.js` | Its choice of terrain and seed, with the preview |
| `partyform.js` | Its character forms, limits and backstory ties |
| `wizard.js` | Moves between steps, and asks before unsaved input is lost |
| `help.js` | Places the texts of the `?` buttons, made with the macro in `help.html` |
| `session.js` | Signing in, also used by the login page |
| `totp.js`, `importer.js`, `providers.js` | Shared with the campaign list and the settings page |

- `/setup` is open without a session only until the account exists. After that it needs
  one, and the step is kept in the address so that a reload returns to it.
- Each provider step saves to the ordinary settings, so there is no separate setup state.
  Recovery codes must be confirmed as saved before the wizard goes on.
- The browser drops a `Secure` cookie sent over plain HTTP. `signIn()` therefore checks that
  the session lasted, and otherwise explains `RPG_COOKIE_SECURE`.
- The New Campaign wizard saves nothing on the server until its last step, which sends the draft
  to `/api/blueprints/apply`. `campaign_service.create()` then builds the world and the party in
  the staging folder, so an invalid character leaves no half-made campaign behind.
- The draft is in `sessionStorage`: it survives a reload, but not the tab, as it is full of
  secrets. Signing out removes it too. Characters are not kept.
- A new field in `schemas/blueprint.py` must be added to `blueprintfields.json`.
  `tests/test_blueprint_form.py` compares them, as no test runs the scripts.
- References follow an entry to its new name when the player leaves the field. While that name is
  empty or used twice they keep the old one, so that two entries are never mixed up.
- With spoilers off, secret fields, unknown entries and issues about them are left out, and only
  counted. Text that is too long is shown as an error, never cut with `maxlength`.
- A whole campaign is drafted from the pitch with two requests: `WORLD` and then `CAST` in
  `draftai.js`. If the second fails, the first is kept, and **Draft empty sections** goes on.
- While the LLM writes, the steps are `inert`, so an answer never replaces a newer edit. Cancel
  only stops waiting: the server finishes the request, which may be billed.
- New entries by the LLM are not the player's own, so hidden ones are only counted while spoilers
  are off. A campaign from a pitch starts with them off, like a preset.
- Undo takes back the latest drafting, and asks first if the player has edited since. It is only
  kept in memory, so not after a reload.
- A draft can be exported once it follows the format, also with errors from `blueprint_check`.
- Only a seed typed by the player is kept in the draft. The last step sends the previewed one.
- The World step makes a new preview if places on the map have changed in Review. Without any, other
  edits keep the world that is shown.
- Species limits are advice. Class limits and names shared with NPCs are also checked by the
  server.
- The `?` buttons are native popovers, so they work by tap, mouse and keyboard. They sit
  beside the label, as a tap inside it would go to the field.
- `llm_warning.html` is shown in the campaign list and the game while `llm_ready` is false.
- `manifest.json` lets browsers install the app. There is no service worker, as the game
  cannot do anything without its server.

## Game page

| File in `static/js/` | Responsibility |
|---|---|
| `app.js` | Plays turns, fetches the state and connects the parts |
| `bubbles.js` | Renders a turn |
| `images.js` | The picture below a turn: shows it, asks for it and waits for it |
| `coins.js` | Coin badge and dialog |
| `combat.js` | The strip below the header with the turn order in combat and death saves |
| `consent.js` | Asks before undoing discards the player's own edits |
| `editturn.js` | Rewords the latest answer |
| `rest.js` | The rest buttons and their dialog |
| `quests.js`, `summary.js` | The quests and the summary in the journal |
| `avatars.js` | Portraits: showing, uploading and painting them |
| `lightbox.js` | A picture in full size |
| `gallery.js` | The gallery page: all pictures, locking, restoring and deleting |
| `species.js` | The choice of species, also for the New Campaign wizard |
| `dice3d.js` | The optional 3D dice |
| `ambience.js` | The optional sound |
| `drawers.js` | The drawer and the inventory |
| `relationships.js` | The people met, what they feel and what they remember |
| `world.js` | The map, places, realms and rumors |
| `hexmap.js` | Draws hexes, also for the preview of a new world |
| `journal.js` | Journal entries, notes and the new-entry dot |
| `characters.js` | The party, the sheets and the level-up dot |
| `characterform.js` | Creating and editing a character |
| `levelup.js` | The level-up dialog |
| `rules.js` | Fetches the rules tables, suggests scores and skills, and reads spell lists |
| `dom.js`, `api.js` | Shared helpers |

- The drawer is one `<dialog>`: beside the story from 64rem, a modal sheet below that.
- The map is only fetched while one of its views is open. It is an SVG that scrolls
  inside the drawer, and the list of places has the same places as text.
- The combat strip shows the turn order during a fight, and otherwise only party members at
  0 hit points. It is hidden when there is nobody to show.
- Forms are outside the lists they edit, so new state never clears what is being typed.
- The newest journal entry seen is kept in `localStorage`, per browser and campaign.
  SQLite reuses the ids of deleted entries, so after Regenerate the page looks up the new
  turn's entry instead of trusting `latest_journal_id`.
- Undo and Regenerate are shown on the turn in `state.undo`. Undo puts the player's text
  back in the text field.
- If the connection is lost during Regenerate, Retry repeats that request with the same
  new id. `POST /turns` could add a turn without replacing the old one.
- A picture's area is kept when its turn is rendered again, so one being made is not
  forgotten. After a reload or a lost connection, `image_pending` says whether to wait. The page
  gives up after 20 minutes and shows Retry, which waits again if the server is still at it.
- Pictures change the height of turns, so `keepPlace()` in `images.js` keeps the text being
  read in place when one above it changes.
- `--visible-height` follows `visualViewport`, because iOS lays the keyboard over the page
  without changing `100dvh`.
- `body[data-ambience]` tints the background. A new track in
  `state_service.AMBIENCE_TRACKS` also needs a colour in `tavern.css`.
- The 3D dice get their results from `messages.dice`, and the turn is shown once they have
  landed. The library is fetched the first time it is needed. Without WebGL, with reduced
  motion or after eight seconds the turn is shown anyway. It needs no exception from the
  content security policy; `@3d-dice/dice-box` was not chosen, as it takes no results.
- Sound starts on a click, as browsers block it before that. `GET /api/ambience` lists the
  files that exist, so without any the button stays hidden.
- `[data-class]` gives characters with a sheet the colour of their class. Others get a
  colour from their name.
- Fonts are in `static/fonts/` with their licences, as the content security policy blocks
  other hosts.
- LLM replies and imported campaigns are untrusted, so text is set with `textContent`.
- The tests run no JavaScript. They only check that the scripts load and that the ids they
  look up exist, so frontend changes need checking in a browser.

## LLM replies

The JSON format is defined by `app/schemas/llm.py` and `app/schemas/state.py`, and shown
to the LLM in `prompt_service.RULES`. Change them together. `PARTY_RULES` and the sheets
are added only when the campaign has characters, and `TEXT_CHECK_RULES` only when it has none.

`turns.parse_status` records how the reply was read, and `raw_reply` keeps the original:

| Status | Meaning |
|---|---|
| `ok` | Valid, possibly inside code fences or other text |
| `repaired` | Trailing commas were removed, or the LLM corrected its `state_changes` |
| `state_rejected` | Messages shown, but invalid `state_changes`, so none were applied |
| `raw_text` | Not usable as JSON; shown as one DM message, with no changes |

Relationship and quest updates and the world's `travel`, `new_landmarks` and `hours_passed` are the
exception: one that cannot be read is left out by itself, as it must not cost the turn its
other changes.

Values that are valid but impossible are limited: coins stop at 0, relationships at ±10,
hit points between 0 and the maximum, and XP at half of what the level takes per turn.
Unknown ambience and changes to characters without a sheet are ignored. If the party lacks the
coins or items a reply takes, a line in the turn says so, which the next prompt has too. The
reply's other changes still apply, so an item that was not paid for is kept.

For a check by the party, the LLM names the character, the kind of check and the DC, and
Python writes the text. The story is written before the result is calculated. If they disagree
and the reply is not corrected, the text says how the story told it. A check
that cannot be read shows its own text or a placeholder, and still uses up a roll.

Some models write a party member's check as a finished text instead. It is shown as it is, and
the app calculates nothing. The log then has a line starting with `unstructured_check`, with the
number of such checks and the model. Only texts that start with a character's full name, or have
them as the speaker, are found.

### Corrections

- With `correct_replies` on, a turn makes at most one more request, before anything is saved. It
  is made if a check's `success` differs from the calculated result, or for `state_rejected`.
- A mismatch asks for the whole reply again, as the state changes followed from the wrong story.
  Invalid state changes alone are asked for alone, and the story is kept.
- A new reply is used only if it is valid, has the same checks in the same order and no
  mismatches. Its story must also differ, or only the claim about it was corrected. Rolls beyond
  the turn's ten are made once, before the correction, so it cannot reroll them.
- `turns.raw_reply` then holds both replies, separated by `CORRECTION_MARK`, whichever was used.
  State changes corrected alone give the status `repaired`.
- **Limits:** only checks with a `success` are compared, so not those of monsters or those written
  as text. That the new story really fits the dice is not checked. A `raw_text` reply is never
  corrected, as a model that often misses the format would double the requests.

A reply with the `finish_reason` `length` was cut off, which the player is told. Such warnings
are kept in `turns.error` of the completed turn, and the API returns them as `note`. Only the
estimated and counted total of a prompt is logged, never the size of a part or of a reply, as
those would tell how much is in the secret notebook.

A request is retried once after a failed connection or a 429, 500, 502 or 503. Timeouts
are not retried, because the answer may already have been billed.

## Provider settings

- API keys are write-only: responses say whether one is saved and show at most its last
  four characters.
- Changing the scheme, host or port of the custom provider or the custom image server
  removes its key unless a new one is sent with it, so a key never reaches another server.
  Redirects are not followed.
- `llm_ready` says that everything needed to play a turn is saved, by the same check that
  playing a turn makes. Only `test-llm` shows whether it works: it sends the saved model a
  short chat request, as listing models can succeed without a valid key.
- `custom_json_mode` sends `response_format` to the custom provider too, for turns, plans,
  campaign drafts and the test. It is off by default, as some servers reject it. OpenRouter
  always gets it.
- Provider error text is never passed on, as it may repeat the request.
- `/v1` is added to the custom provider's address if it has no path. Image servers keep
  theirs as it is.
- With `ollama_unload`, the custom provider's models are unloaded between the image prompt
  and the picture, if the image server is local. This uses Ollama's own `/api/generate`, and
  a failure is only logged.
- The prompt translator has its own provider and model. Without a model, the Dungeon
  Master's provider and model are used.
- The translator's instructions and the ComfyUI workflow have built-in texts. They are not
  stored while unchanged, so a better default reaches everyone, and saving an empty text
  restores them.

## Migrations

`PRAGMA user_version` is the only version source. To change a schema, append a
migration to the tuple in `app/db/migrations.py`; never edit one that has shipped.
Each migration commits together with its version number. `tests/test_migrations.py` holds
a checksum of each shipped migration, so a new one needs a line there too.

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

After migrating, every character sheet is validated, as the schema cannot check its JSON.
One invalid sheet rejects the archive. So does an invalid world, relationship, quest,
summary or row
in `scene_images`, but a row whose file is missing is only dropped, as a lost picture
should not cost the whole story.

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
| `GET`, `POST /api/campaigns` | List; create with its world and party, or not at all |
| `GET /api/blueprints`, `/api/blueprints/{id}` | List the presets; read a whole one |
| `POST /api/blueprints/validate` | Check a blueprint and fill in its defaults |
| `POST /api/blueprints/map` | Preview the world of a blueprint, with its known places |
| `POST /api/blueprints/generate` | Let the LLM write sections of a blueprint; waits for the answer |
| `POST /api/blueprints/apply` | Make a campaign from a blueprint and a party, or not at all |
| `GET /api/world-preview` | The land around the start of a world, by `terrain` and `seed` |
| `GET`, `PATCH`, `DELETE /api/campaigns/{slug}` | Read, edit, move to trash |
| `GET /api/campaigns/{slug}/export` | Download zip |
| `POST /api/campaigns/import` | Upload zip as the request body |
| `GET /api/campaigns/{slug}/turns` | Latest turns; page back with `before` and `limit` |
| `POST /api/campaigns/{slug}/turns` | Play or retry a turn; waits for the answer |
| `POST /api/campaigns/{slug}/rest` | Take a Short or Long Rest as a turn |
| `PATCH /api/campaigns/{slug}/turns/{client_turn_id}` | Reword the latest completed turn |
| `POST /api/campaigns/{slug}/turns/{client_turn_id}/undo` | Undo the latest completed turn |
| `POST /api/campaigns/{slug}/turns/{client_turn_id}/regenerate` | Replace the latest completed turn; waits for the answer |
| `POST /api/campaigns/{slug}/turns/{client_turn_id}/image` | Make or replace a turn's picture; waits for it |
| `GET /api/campaigns/{slug}/scene-images/{filename}` | The picture itself |
| `GET /api/campaigns/{slug}/state` | Coins, combat, items, NPCs, relationships, characters, ambience, newest DM journal id, turn that can be undone |
| `POST /api/campaigns/{slug}/coins` | Add coins, or remove with negative amounts |
| `POST /api/campaigns/{slug}/items` | Add an item |
| `PATCH`, `DELETE /api/campaigns/{slug}/items/{id}` | Edit, remove an item |
| `GET`, `POST /api/campaigns/{slug}/journal` | Entries, newest first and paged like turns; add a note |
| `PATCH`, `DELETE /api/campaigns/{slug}/journal/{id}` | Edit, delete a player's note |
| `GET`, `PATCH /api/campaigns/{slug}/summary` | The summary of the older story; correct it |
| `POST /api/campaigns/{slug}/quests` | Add a quest |
| `PATCH`, `DELETE /api/campaigns/{slug}/quests/{id}` | Edit, delete a quest |
| `POST /api/campaigns/{slug}/characters` | Create a character |
| `PATCH`, `DELETE /api/campaigns/{slug}/characters/{id}` | Edit, delete a character |
| `GET`, `POST /api/campaigns/{slug}/characters/{id}/level-up` | Choices for the next level; apply them |
| `PUT`, `POST`, `DELETE /api/campaigns/{slug}/characters/{id}/avatar` | Upload, paint, remove a portrait |
| `GET /api/campaigns/{slug}/characters/avatars/{filename}` | The portrait itself |
| `GET /api/images` | Every picture of every campaign, for the gallery |
| `GET`, `DELETE /api/images/{slug}/{type}/{filename}` | The picture file; delete it |
| `PUT`, `DELETE /api/images/{slug}/{type}/{filename}/lock` | Lock or unlock it |
| `POST /api/images/{slug}/{type}/{filename}/restore` | Use a locked picture again |
| `DELETE /api/images/unused` | Delete pictures that are neither in use nor locked |
| `POST /api/campaigns/{slug}/relationships` | Add a relationship |
| `PATCH`, `DELETE /api/campaigns/{slug}/relationships/{id}` | Set the score, delete |
| `POST /api/campaigns/{slug}/relationships/{id}/events` | Add a memory |
| `DELETE /api/campaigns/{slug}/relationships/{id}/events/{event_id}` | Delete a memory |
| `GET /api/campaigns/{slug}/world` | The known map around the party, or around `q` and `r` within `radius` |
| `POST /api/campaigns/{slug}/world` | Create the world; `replace` starts another |
| `PATCH /api/campaigns/{slug}/world` | Turn the world on or off |
| `POST /api/campaigns/{slug}/world/position` | Move the party |
| `POST /api/campaigns/{slug}/world/landmarks` | Add a place |
| `PATCH`, `DELETE /api/campaigns/{slug}/world/landmarks/{id}` | Edit, delete a place |
| `PATCH /api/campaigns/{slug}/world/realms/{id}` | Rename a realm or change its note |
| `GET /api/ambience` | Sounds the player has added, by ambience |
| `GET /api/rules/dnd5e` | Classes, skills, feats and spells from the SRD |
| `GET /api/campaigns/{slug}/log` | Story log, `format=md` or `json` |
| `GET`, `PATCH /api/settings` | LLM and image settings with masked keys, and `llm_ready` |
| `POST /api/settings/test-llm` | Ask the saved Dungeon Master model for a short answer |
| `GET /api/settings/models` | Text models offered by `provider` |
| `GET /api/settings/image-models` | Image models offered by `provider` |
