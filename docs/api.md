# API

[Documentation](index.md) · [Architecture](architecture.md) ·
[Troubleshooting](troubleshooting.md)

The frontend uses this JSON API for everything. It is internal to the app: it has no version
number, and OpenAPI, `/docs` and `/redoc` are turned off.

## Conventions

- **Session:** everything under `/api` needs the `rpg_session` cookie, except
  `GET /api/auth/status`, `POST /api/auth/setup` and `POST /api/auth/login`.
- **Origin:** requests other than `GET`, `HEAD` and `OPTIONS` must have an `Origin` header equal
  to [`RPG_PUBLIC_ORIGIN`](configuration.md#rpg_public_origin). Browsers add it themselves.
- **Bodies:** JSON, at most 1 MiB. Imports and portraits are sent as the raw file, not as a form.
  Imports have [their own limit](configuration.md#rpg_max_upload_mb).
- **Partial updates:** `PATCH` changes only the fields that are sent.
- **Empty answers:** `204` has no body.

Errors look like this:

```json
{"error": {"code": "turn_in_progress", "message": "The Dungeon Master is still answering the last turn"}}
```

| Status | Codes |
|---|---|
| 400 | `bad_request` |
| 401 | `not_authenticated`, `totp_required` |
| 403 | `forbidden`, `bad_origin` |
| 404 | `not_found` |
| 409 | `conflict`, `turn_in_progress`, `image_in_progress`, `edits_would_be_lost`, `mature_not_confirmed` |
| 413 | `payload_too_large` |
| 422 | `validation_error`, `invalid_archive`, `invalid_blueprint`, `invalid_character`, `invalid_image` |
| 429 | `too_many_attempts` |
| 502 | `llm_error`, `image_error` |
| 503 | `campaign_unavailable` |

A `validation_error` also has `issues`, a list with the `path` and `message` of each invalid
field, such as `npcs.2.name`. The submitted values are never repeated.

Errors from the framework itself, such as an unknown address, have the code `http_error`.

### Example with curl

This needs `RPG_COOKIE_SECURE=false` and an account without 2FA:

```sh
curl -c cookies.txt -H "Origin: http://localhost:8000" -H "Content-Type: application/json" \
  -d '{"username": "<name>", "password": "<password>"}' http://localhost:8000/api/auth/login
curl -b cookies.txt http://localhost:8000/api/campaigns
```

Delete `cookies.txt` afterwards, as it gives access to the account.

## Endpoints

### Health and account

| Method and path | Purpose |
|---|---|
| `GET /healthz` | Whether the server runs. It does not test the databases or the LLM |
| `GET /api/auth/status` | Whether setup is needed and the session is valid |
| `POST /api/auth/setup` | Create the account: `token`, `username`, `password` |
| `POST /api/auth/login` | Sign in: `username`, `password`, and `code` with 2FA |
| `POST /api/auth/logout` | Sign out |
| `POST /api/auth/totp/setup` | Start 2FA; returns the secret and a QR code |
| `POST /api/auth/totp/confirm` | Turn 2FA on; returns recovery codes |
| `POST /api/auth/totp/disable` | Turn 2FA off |

### Campaigns

| Method and path | Purpose |
|---|---|
| `GET /api/campaigns` | List |
| `POST /api/campaigns` | Create, with its world and characters |
| `GET /api/campaigns/{slug}` | Read |
| `PATCH /api/campaigns/{slug}` | Change name, premise, rules tag or `content_rating` |
| `DELETE /api/campaigns/{slug}` | Move to the trash |
| `GET /api/campaigns/{slug}/export` | Download as zip |
| `POST /api/campaigns/import` | Upload a zip as the raw body |
| `GET /api/campaigns/{slug}/log` | Story log, `format=md` or `json` |
| `GET /api/world-preview` | Land around a possible start, by `terrain` and `seed` |

### Campaign blueprints

| Method and path | Purpose |
|---|---|
| `GET /api/blueprints` | List the presets |
| `GET /api/blueprints/{preset_id}` | A whole preset, secrets included |
| `POST /api/blueprints/validate` | Check a blueprint; returns it with defaults, `errors` and `warnings` |
| `POST /api/blueprints/map` | Preview the world of a blueprint. Stores nothing |
| `POST /api/blueprints/generate` | Let the LLM write `sections`. Waits for the answer |
| `POST /api/blueprints/apply` | Make a campaign: `blueprint`, `characters`, `confirm_mature` |

A blueprint is at most 512 KB. One that does not follow the format gets `422 validation_error`.
Otherwise `validate` answers `200`, and `errors` lists what keeps it from being applied. `apply`
then answers `422 invalid_blueprint`. With the rating `nsfw` or `explicit` and without
`confirm_mature`, both `apply` and `generate` answer `409 mature_not_confirmed`.

If any location has a `map`, `apply` puts the locations on the world map and fits the land to them.
Without a `seed` in `start`, it looks for one that fits, which can take a few seconds.
`GET /api/world-preview` does not show these places.

`map` takes a blueprint, as `validate` does, and answers with `seed`, `position`, `terrain`,
`hexes`, `places` and `warnings`. To get the same world from `apply`, send the `seed` in `start`.
`places` has only those the players know, also if they are beyond `hexes`. The `warnings` are about
where places ended up and stop nothing. Those with `spoiler` tell something hidden. A blueprint that
cannot be applied gets `422 invalid_blueprint`. One without a world gets `409 conflict`, and so does
one without places on the map if its `seed` lacks the starting terrain.

`generate` takes these fields and stores nothing:

| Field | Meaning |
|---|---|
| `pitch` | The idea in the player's own words, up to 4,000 characters |
| `blueprint` | The draft so far. Here its title may be missing |
| `sections` | What to write: `metadata`, `premise`, `tone`, `setting`, `locations`, `factions`, `start`, `faction_relations`, `npcs`, `story`, `players` |
| `mode` | `generate` fills what is empty, `expand` also adds entries, `regenerate` replaces |
| `entry` | With `regenerate`, only this entry of the section, such as `npcs.2` or `story.acts.0` |
| `confirm_mature` | Needed for the ratings `nsfw` and `explicit` |

The answer is `{"sections": {...}}` with the whole new value of each section that changed. A reply
that is cut off or cannot be read gives `502 llm_error`. With nothing empty to fill in, or a
context that is too small, the answer is `409 conflict` and the LLM is not asked.

### Playing

The paths in this section and the next two are below `/api/campaigns/{slug}`.

| Method and path | Purpose |
|---|---|
| `GET /turns` | Latest turns; `limit` 1–100, and `before` a turn id |
| `POST /turns` | Play or retry: `client_turn_id`, `text`, `ooc`. Waits for the answer |
| `POST /rest` | Rest: `client_turn_id`, `kind`, `hit_dice`, `recover`, `narrate`, `text` |
| `PATCH /turns/{client_turn_id}` | Reword the latest answer |
| `POST /turns/{client_turn_id}/undo` | Undo the latest turn: `discard_edits` |
| `POST /turns/{client_turn_id}/regenerate` | Replace the latest turn: new `client_turn_id`, `discard_edits` |
| `POST /turns/{client_turn_id}/image-draft` | Write an image prompt: `generalize`, `automatic`. `null` if an automatic one has no scene brief |
| `GET /image-drafts` | Drafts and queued ones |
| `PATCH /image-drafts/{client_turn_id}` | Edit `positive_prompt`, `negative_prompt` |
| `DELETE /image-drafts/{client_turn_id}` | Discard, or cancel a queued one |
| `POST /image-drafts/queue` | Paint `client_turn_ids` in the background. `202` |
| `GET /scene-images/{filename}` | The picture file |
| `GET /state` | Everything around the story except the journal and the map |

`client_turn_id` is chosen by the client: 8 to 64 letters, digits or hyphens. Sending the same
id again never plays a completed turn twice, so a request can be repeated safely after a lost
connection.

A completed turn can have a `note`, a warning such as that the reply was cut off. `error` is only
for failed turns.

A draft has a `status` of `draft` or `queued`, and a `note` if something went wrong. The answer
to painting a portrait can also have a `note`, such as that the campaign's own image model is
missing. It is not stored, so it is `null` when read later.

### State

| Method and path | Purpose |
|---|---|
| `POST /coins` | Add coins, or remove with negative amounts |
| `POST /items` | Add an item |
| `PATCH /items/{item_id}`, `DELETE /items/{item_id}` | Edit or remove an item |
| `GET /journal` | Entries, newest first; `limit` and `before` |
| `POST /journal` | Add a note |
| `PATCH /journal/{entry_id}`, `DELETE /journal/{entry_id}` | Edit or delete a note of the player's own |
| `GET /summary`, `PATCH /summary` | Read or correct the summary |
| `POST /combat/next` | Move on to the next combatant who can act |
| `POST /combat/end` | End the fight |
| `POST /combat/enemies/{combatant_id}/hp` | Correct an enemy's hit points by `delta` |
| `POST /quests` | Add a quest |
| `PATCH /quests/{quest_id}`, `DELETE /quests/{quest_id}` | Edit or delete a quest |
| `POST /relationships` | Add a relationship |
| `PATCH /relationships/{relationship_id}`, `DELETE /relationships/{relationship_id}` | Set the score, or delete |
| `POST /relationships/{relationship_id}/events` | Add a memory |
| `DELETE /relationships/{relationship_id}/events/{event_id}` | Delete a memory |

### Characters and world

| Method and path | Purpose |
|---|---|
| `POST /characters` | Create a character |
| `PATCH /characters/{character_id}`, `DELETE /characters/{character_id}` | Edit or delete |
| `GET /characters/{character_id}/level-up` | Choices for the next level |
| `POST /characters/{character_id}/level-up` | Apply the choices |
| `PUT /characters/{character_id}/avatar` | Upload a portrait as the raw body |
| `POST /characters/{character_id}/avatar` | Paint a portrait. Waits for it |
| `DELETE /characters/{character_id}/avatar` | Remove the portrait |
| `GET /characters/avatars/{filename}` | The portrait file |
| `GET /world` | The known map; `q`, `r` and `radius` up to 20 |
| `POST /world` | Create a world; `replace` starts another |
| `PATCH /world` | Turn the world on or off |
| `POST /world/position` | Move the party |
| `POST /world/landmarks` | Add a place |
| `PATCH /world/landmarks/{landmark_id}`, `DELETE /world/landmarks/{landmark_id}` | Edit or delete a place |
| `PATCH /world/realms/{realm_id}` | Rename a realm or change its note |

### Gallery

`{image}` is `/api/images/{slug}/{type}/{filename}`, where `type` is `scene` or `portrait`.

| Method and path | Purpose |
|---|---|
| `GET /api/images` | Every picture; `show` is `all`, `scene`, `portrait` or `unused` |
| `GET {image}` | The picture file, in use or not |
| `DELETE {image}` | Delete it. One in use needs `detach=true`; a locked one must be unlocked first |
| `PUT {image}/lock` | Keep a picture in use when it is replaced |
| `DELETE {image}/lock` | Unlock. A picture not in use is deleted, and needs `discard=true` |
| `POST {image}/restore` | Use a locked picture again |
| `DELETE /api/images/unused` | Delete every picture that is neither in use nor locked |

### Settings

| Method and path | Purpose |
|---|---|
| `GET /api/settings` | All settings, with masked keys and `llm_ready` |
| `PATCH /api/settings` | Change [settings](configuration.md#settings-in-the-app); `null` removes a key |
| `POST /api/settings/test-llm` | Ask the saved model for a short answer |
| `GET /api/settings/models` | LLM models; `provider` is `openrouter` or `custom` |
| `GET /api/settings/image-models` | Image models; `provider` can also be `comfyui` |
| `GET /api/ambience` | Ambient sounds that exist |
| `GET /api/rules/dnd5e` | SRD tables |

`llm_ready` only says that the needed settings are saved. Use `test-llm` to see if they work.

`disabled` is a value of the setting `image_provider`, not a server with models, so
`image-models?provider=disabled` answers `422 validation_error`. While the saved
`image_provider` is `disabled`, making a picture or painting a portrait answers `409 conflict`,
but models can still be listed for the other providers.

## How the frontend uses it

FastAPI serves page shells without data: `/`, `/setup`, `/login`, `/settings`, `/campaigns/new`
and `/play/{slug}`. The modules in `static/js/` load the data. Their JSON calls go through
`api()` in `static/js/api.js`, which turns error bodies into `ApiError`.

Playing a turn in `static/js/app.js`:

1. Create a random `client_turn_id` and show the turn as pending.
2. `POST /turns` and wait. There is no streaming and no WebSocket.
3. Show the answer, after the optional 3D dice.
4. In automatic mode, start `POST /turns/{client_turn_id}/image-draft` with `automatic`.
5. `GET /state` and update coins, combat, characters and Undo.

If the request fails, the page fetches `/turns` to see what happened. It polls every 3 seconds
while a turn is still `pending`, and `/image-drafts` while one is `queued`. A turn has
`image_pending` while its prompt is written or its picture painted. If the outcome is unknown, **Retry** sends the same `client_turn_id`.

For Undo and Regenerate, `undo.warning` in `/state` tells the page to ask before the player's own
edits are lost. See [Undo and snapshots](architecture.md#undo-and-snapshots).
