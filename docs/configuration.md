# Configuration

[Documentation](index.md) · [Setup](setup.md) · [Local setup](local-setup.md)

There are two kinds of configuration:

- **Environment variables** control the server. They are read once, at startup.
- **Settings** control the LLM and images. They are changed in the app and stored in
  `global.db`, **including API keys, which are not encrypted**. There are no environment
  variables for them.

## Environment variables

Every variable is optional. An empty value counts as unset. The app reads `.env` in the project
folder (beside the executable in a bundled build), and variables in the environment win.
An invalid value stops the app from starting.

| Variable | App default | `.env.example` | `docker-compose.yml` |
|---|---|---|---|
| `RPG_DATA_DIR` | `data` | `./data` | `/app/data`, fixed |
| `RPG_HOST` | `127.0.0.1` | `127.0.0.1` | `0.0.0.0`, fixed |
| `RPG_PORT` | `8000` | `8000` | `8000`, fixed |
| `RPG_PUBLIC_ORIGIN` | `http://localhost:<RPG_PORT>` | `http://localhost:8000` | `http://localhost:8000` |
| `RPG_COOKIE_SECURE` | `true` | `false` | `false` |
| `RPG_TRUSTED_PROXIES` | empty | empty | empty |
| `RPG_MAX_UPLOAD_MB` | `500` | `500` | `500` |
| `RPG_MAX_UNCOMPRESSED_MB` | `2048` | `2048` | `2048` |
| `RPG_MAX_IMPORT_FILES` | `5000` | `5000` | `5000` |
| `RPG_LOG_LEVEL` | `INFO` | `INFO` | `INFO` |

The `Dockerfile` also sets `RPG_HOST=0.0.0.0`, `RPG_PORT=8000` and `RPG_DATA_DIR=/app/data`.
Values in the Compose column that are not fixed can be changed in the shell or `.env`.
The names say `MB`, as in the code, but the values are in MiB.

### `RPG_DATA_DIR`

Folder for databases, pictures, backups, trash and temporary files. A relative path starts at
the project folder, or beside the executable in a bundled build. `~` is expanded. The app
creates the folder and makes it readable by its owner only.

### `RPG_HOST`

Address to listen on. `127.0.0.1` accepts connections from the same computer only, and
`0.0.0.0` from every IPv4 interface. Inside a container it must be `0.0.0.0`, unless the
container uses host networking.

### `RPG_PORT`

Port to listen on, a positive integer. It also changes the default of `RPG_PUBLIC_ORIGIN`.

### `RPG_PUBLIC_ORIGIN`

The exact scheme, host and port in the browser's address bar, starting with `http://` or
`https://` and without a path. Every request that changes something must have this `Origin`, or
it is rejected with `403 bad_origin`. Only one origin is accepted, so `localhost` and
`127.0.0.1` cannot both work.

### `RPG_COOKIE_SECURE`

`true`, `1`, `yes` or `on`; or `false`, `0`, `no` or `off`. With `true`, browsers keep the
session cookie over HTTPS only. Use `false` for plain HTTP. Some browsers make an exception for
`localhost`, but do not rely on it.

### `RPG_TRUSTED_PROXIES`

Comma-separated IP addresses or CIDR ranges, such as `172.18.0.2` or `172.18.0.0/16`.
`X-Forwarded-For` is believed only from these. It decides which address failed sign-ins are
counted for. If it is empty behind a proxy, all visitors share one limit. If it is too broad,
visitors can avoid the limit.

### `RPG_MAX_UPLOAD_MB`

Largest campaign import, in MiB. A reverse proxy may have a lower limit of its own.

### `RPG_MAX_UNCOMPRESSED_MB`

Largest total size of an import once unpacked, in MiB.

### `RPG_MAX_IMPORT_FILES`

Most entries allowed in an imported zip, folders included.

### `RPG_LOG_LEVEL`

`DEBUG`, `INFO`, `WARNING` or `ERROR`, for the app's own messages. `DEBUG` also logs the final
prompt, prefix included, and the whole negative prompt just before they are sent to ComfyUI.
They tell what happens in the story, so turn it off again afterwards.

## Settings in the app

These are the field names in [`/api/settings`](api.md#settings). "Needed for" says what does not
work without the field.

### Language models

| Field | Default | Options | Effect and requirement |
|---|---|---|---|
| `llm_provider` | `openrouter` | `openrouter`, `custom` | Who runs the Dungeon Master. Ollama is `custom` |
| `llm_model` | empty | Up to 200 characters | Needed for playing |
| `context_tokens` | not set | 2,048 to 10,000,000, or `null` | [Context size](#context-size) of the Dungeon Master's model |
| `correct_replies` | `true` | `true`, `false` | [Correct mistakes](#correcting-mistakes) with one more request. Applies to **all campaigns** |
| `openrouter_api_key` | none | Up to 512 visible ASCII characters | Needed for OpenRouter |
| `custom_base_url` | empty | `http(s)` address without username or query | Needed for `custom`. `/v1` is added if there is no path |
| `custom_api_key` | none | As above | Optional |
| `custom_json_mode` | `false` | `true`, `false` | Ask the custom provider for JSON with `response_format`. Some servers reject it |
| `prompt_translator_provider` | `openrouter` | `openrouter`, `custom` | Used only if the translator has a model |
| `prompt_translator_model` | empty | Up to 200 characters | Empty uses the Dungeon Master's provider and model |
| `prompt_translator_instructions` | built-in text | Up to 4,000 characters | How scenes become image prompts. Empty restores the default |

The Dungeon Master's model also writes the summaries, the secret plan and campaign drafts.

### Correcting mistakes

With `correct_replies` on, the Dungeon Master's model is asked once more if its story contradicts
a check that the app has calculated, or if its state changes are invalid. The first reply is kept
if the new one is no better. Other turns cost nothing extra, but a corrected one can take twice
as long.

The setting is **global, not per campaign**, and is read when a turn is played. To run parallel
experiments with different values, start separate servers with a `RPG_DATA_DIR` each. Turn it off
to measure latency or compare models, in Settings or with
`PATCH /api/settings` and `{"correct_replies": false}`.

Each mistake is logged, also while it is off:

```text
correct_replies in <campaign>: reason=story_mismatch outcome=corrected seconds=4.2 model=<model>
```

| Field | Value | Meaning |
|---|---|---|
| `reason` | `story_mismatch` | The story contradicts the dice |
| | `invalid_state` | The state changes are invalid |
| | `both` | Both of these |
| `outcome` | `corrected` | The new version is used |
| | `kept_invalid` | It could not be read, was cut off or had invalid changes |
| | `kept_changed_checks` | It changed, added or removed a check |
| | `kept_mismatch` | It still contradicts the dice, or the story was not changed |
| | `failed` | The request failed |
| | `skipped_cut_off` | Not tried, as the first reply was cut off |
| | `skipped_context` | Not tried, as there was no room in the [context](#context-size) |
| | `disabled` | Not tried, as the setting is off |

### Generation settings

Each use of a language model can have its own settings, under **Settings → Dungeon Master →
Generation settings**. The field names start with the use: `turn`, `plan`, `summary`, `draft` or
`image_prompt`, as in `turn_temperature`. `draft` applies to campaigns drafted in the New Campaign
wizard, which need the longest replies. `image_prompt` applies to the prompt translator, for
scenes and portraits, whichever model it uses.

| Field | Default | Options |
|---|---|---|
| `<use>_temperature` | not set, which means 0.2 for `image_prompt` | 0 to 2, or `null` |
| `<use>_top_p` | not set | 0.01 to 1, or `null` |
| `<use>_max_tokens` | not set | Whole number from 64 to 200,000, or `null` |

What is not set is not sent, so the server's default applies. The exception is
`image_prompt_temperature`, as small models keep to tags better at 0.2. **Test connection**
never sends them, so a server that rejects one only does so when it is used.

`max_tokens` is the actual limit for a reply. [Context size](#context-size) only keeps room for
one in the prompt, and neither changes the other. Set too low, turns are cut off, and plans and
summaries are thrown away and tried again later, which may cost money. Reasoning often counts
toward the limit too.

### Context size

`context_tokens` tells the app how much the model has room for. **It does not change the
server**, as Ollama's `/v1` API has no way to set the context size, so it must match what the
[server is set to](local-setup.md#2-set-up-the-llm). Without it, prompts are only held back by
the [fixed limits](#fixed-limits), and a server with less room may cut off the rules unseen.

With it, a quarter of the context, at most 4,096 tokens, is kept free for the reply. Tokens are
estimated carefully, at three bytes each. If a turn does not fit, parts are left out in this
order: the journal, places and rumors, character profiles, people met, relationships, the
Dungeon Master's private preparations, quests, items, sheets other than the first, the summary
and last the recent story. The format rules, the dice and your text always stay. If even they
do not fit, the turn says so.

Older turns are also summarized sooner, so that they are in the summary before they leave the
prompt. Below about 8,192 tokens the rules take most of the room, and recent turns can be lost
all the same. 16,384 or more is recommended.

### Images

| Field | Default | Options | Effect and requirement |
|---|---|---|---|
| `image_provider` | `disabled` | `disabled`, `comfyui`, `openrouter`, `custom` | Who makes pictures |
| `image_mode` | `manual` | `manual`, `automatic` | On request, or after every turn |
| `image_model` | empty | Up to 200 characters | Needed, unless a ComfyUI workflow has no `%model%` |
| `image_size` | empty | `<width>x<height>`, 3 or 4 digits each | Empty is `1216x832` for ComfyUI, and the server's choice for others. ComfyUI scenes with four to six people painted in two steps are always `1344x1024` |
| `image_prompt_prefix` | empty | Up to 4,000 characters | Put before every prompt |
| `image_negative_prompt` | built-in list | Up to 4,000 characters | ComfyUI only |
| `comfyui_base_url` | empty | `http(s)` address | Needed for `comfyui` |
| `comfyui_workflow` | built-in SDXL workflow | JSON in API format, up to 200,000 characters | Empty restores the default |
| `image_base_url` | empty | `http(s)` address, with any `/v1` | Needed for `custom`. **`/v1` is not added** |
| `image_api_key` | none | As above | Optional, for `custom` |
| `ollama_unload` | `false` | `true`, `false` | Unload the custom provider's models before a picture is made by `comfyui` or `custom` |

Portraits use the same settings but are square: 1024x1024, unless a non-ComfyUI provider has
no size set. They get a background and light that fit the campaign, so leave those out of a
character's appearance, which is also used in scenes. There, clothes and weapons after
`Usually wears:` are only drawn if they fit the scene. Write the age of adults too, as the
built-in instructions keep pictures of anyone whose age is unclear at `rating:general`. The
`rating:*` tags in the built-in translator instructions are designed for tag-based models, such
as Illustrious.

With ComfyUI, a portrait also loads the character's LoRA, if ComfyUI has the file and its weight
is above 0.

A campaign can change these with the `style_profile` of its blueprint:

| Field | Effect | Servers |
|---|---|---|
| `positive` | Put after `image_prompt_prefix` | All |
| `negative` | Added to `image_negative_prompt` | ComfyUI |
| `rating_tags` | Adds `rating_safe` for the ratings `general` and `sensitive` | All |
| `checkpoint` | Replaces `image_model`. If ComfyUI lacks it, `image_model` is used and a note says so | ComfyUI, with `%model%` |
| `scene_size`, `portrait_size` | Replace the size | ComfyUI, and others if `image_size` is set |
| `steps`, `cfg` | Replace 28 and 6 | ComfyUI, with `%steps%` and `%cfg%` |

The negative prompt is `image_negative_prompt`, then the style's `negative`, and then terms for
the campaign's content rating, which Settings does not show: `nsfw, nudity, sexual content, gore`
for `general` and `sensitive`, `sexual acts` for `nsfw`, and nothing for `explicit`.

If a blueprint is rated `nsfw` or `explicit` but its campaign no longer is, `positive` and
`checkpoint` are ignored.

API keys are stored unencrypted in `global.db`. The API shows at most their last four
characters. Changing the scheme, host or port of a custom address removes its key unless you
send a new one.

### ComfyUI workflow

Export your workflow from ComfyUI with **Export (API)** and paste it under
**Settings → Scene images → Workflow**. It must have `%prompt%` in a node's inputs, and a Save
Image or Preview Image node. These placeholders are also filled in: `%negative_prompt%`,
`%seed%`, `%width%`, `%height%`, `%model%`, `%steps%` and `%cfg%`. Write them in quotes; numbers
are inserted as numbers.

## Fixed limits

These are constants in the code and cannot be configured.

| Limit | Value | Defined in |
|---|---|---|
| Request body, except imports | 1 MiB | `app/config.py` |
| Import compression ratio, above 10 MiB | 200:1 | `app/config.py` |
| Session length | 30 days | `app/config.py` |
| Failed sign-ins | 5 per address in 15 minutes | `app/services/auth_service.py` |
| LLM answer | 300 s | `app/services/llm_service.py` |
| LLM connection test | 90 s | `app/services/llm_service.py` |
| Connecting to an LLM or image server | 5 s | `llm_service.py`, `image_service.py` |
| Picture from ComfyUI, including its queue | 300 s | `app/services/image_service.py` |
| Picture size | 32 MiB | `app/services/image_service.py` |
| Wait for a database lock | 10 s | `app/db/connection.py` |
| Recent story in the prompt | 50 turns or 24,000 characters, less in a small [context](#context-size) | `turn_service.py`, `prompt_service.py` |
| Summary starts at | 40 turns or 18,000 characters, less in a small context | `app/services/memory_service.py` |
| Snapshots kept for Undo | 20 turns | `app/services/state_service.py` |
