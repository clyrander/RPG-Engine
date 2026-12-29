# Troubleshooting

[Documentation](index.md) · [Setup](setup.md) · [Local setup](local-setup.md) ·
[Configuration](configuration.md)

## Check this first

1. **Is the app running?** `curl http://localhost:8000/healthz` should answer
   `{"status":"ok"}`.
2. **What does the log say?** Use `docker compose logs --tail 100 rpg-engine`, or the console if
   the app runs from source.
3. **Can the app reach the LLM and image server?** Test from where the app runs. With Docker,
   that is [inside the container](local-setup.md#4-docker-only-let-the-container-reach-the-host).

## Starting and signing in

| Symptom | Likely cause and fix |
|---|---|
| The container runs, but the page does not load | `RPG_HOST` is `127.0.0.1` in the container. It must be `0.0.0.0`, as in the included Compose file |
| The app stops at once | An invalid environment variable, a port in use or a data folder it cannot write to. The log says which |
| `bad_origin`, or "Requests must come from" | The address bar differs from [`RPG_PUBLIC_ORIGIN`](configuration.md#rpg_public_origin). Often `127.0.0.1` instead of `localhost` |
| The password is right, but the browser did not keep the cookie | Plain HTTP with `RPG_COOKIE_SECURE=true`. Set it to `false` and restart |
| The setup token is incorrect | It changes at every start. Use the latest one in the log |
| "Too many failed attempts" | Wait 15 minutes. If it affects everyone behind a proxy, set `RPG_TRUSTED_PROXIES` |
| Lost password | There is no reset function. Recovery codes only replace the 2FA code |

After changing `.env`, run `docker compose up -d`. `docker compose restart` does not apply it.

## The LLM cannot be reached

| Message | Check |
|---|---|
| "could not be reached" | Is the server running? With Docker, use `host.docker.internal` instead of `localhost`. On Linux, Ollama must also listen beyond `127.0.0.1`, and the firewall must allow Docker's networks |
| "did not find the model or address" | The model name must match the list exactly. The address should end in `/v1` |
| "did not accept the request" | The server refused it. Turn off **Ask for JSON replies** in Settings if it is on, empty the [generation settings](configuration.md#generation-settings), and read the LLM server's log |
| "took too long to answer" | The limit is 300 seconds. Use a smaller model, and check in `ollama ps` that it fits on the graphics card |
| "sent an empty reply" | The model may have used all its tokens on reasoning. Try another model or more context |
| "Choose a Dungeon Master model in Settings first" | The model is not saved |

When playing, a failed connection and the statuses 429, 500, 502 and 503 are normally retried
once. Timeouts are not. The app hides the server's own error text, so look for it in that
server's log.

## The LLM returns broken JSON

| What you see | Meaning |
|---|---|
| "This reply was not in the expected format, so no changes were saved." | No usable JSON. The text is shown, but the reply changed nothing |
| "The changes in this reply could not be read, so none were saved." | The messages were fine, but the state changes were not |
| A failed turn: "a reply that could not be read" | Nothing in the reply could be shown safely |
| "The model ran out of tokens" | The reply was cut off. Raise **Max tokens** in the [generation settings](configuration.md#generation-settings) if it is set, or the context length or token limit in the LLM server |
| "The context size in Settings was too small for this turn" | The rules did not fit. Raise the context length in the server, and then [in Settings](configuration.md#context-size) |

What to do:

1. Press **Regenerate**. The dice stay the same.
2. If it happens often, raise the
   [context length](local-setup.md#2-set-up-the-llm). When the prompt does not fit, the model
   may never see the format rules.
3. Try a larger model, or one that is better at following instructions.
4. Correct coins, items and sheets by hand if you want to keep the answer.

The commands below list the latest results without showing any secrets.

> The column `raw_reply` has the full reply, **which can include secret plot details**. The
> example does not read it. Leave it out if you want to be surprised.

From source:

```sh
.venv/bin/python - data/campaigns/<slug>/campaign.db <<'EOF'
import sqlite3, sys
conn = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
query = "SELECT id, status, parse_status, model, error FROM turns ORDER BY id DESC LIMIT 10"
for row in conn.execute(query):
    print(row)
EOF
```

With Docker, replace the first line with
`docker compose exec -T rpg-engine python - data/campaigns/<slug>/campaign.db <<'EOF'`.
[Statuses](architecture.md#reading-the-reply) are explained under Architecture.

## The story forgets things, or has no secret plot

- "Could not summarize" in the log: the summary failed. The next ordinary turn tries again.
- "Could not plan" in the log: the plan failed. The game goes on, and the app tries again
  after five more turns.
- Read and correct the summary under **Journal**.
- Summaries are only started by ordinary turns, not by rests or Regenerate.

## Turns that seem stuck

- **"The Dungeon Master is still answering the last turn":** wait. The plan and the answer are
  separate requests with a limit of 300 seconds each.
- **"This turn was interrupted":** the app stopped during the turn. Press **Retry**.
- **The proxy gives up first:** raise its timeouts as in the
  [README](../README.md#https-behind-nginx-proxy-manager). The turn goes on in the app
  meanwhile.
- **Undo is missing:** there is no completed turn, or its snapshot is missing or damaged.

## ComfyUI and pictures

| Message | Check |
|---|---|
| "could not be reached. Is it running?" | The address, `--listen` with Docker, and the firewall |
| "did not accept the request" | The checkpoint, or a node that is not installed. Read ComfyUI's console |
| "could not finish the workflow" | An error while drawing, often too little graphics memory. Read ComfyUI's console |
| "took too long to make the image" | Over 300 seconds, or 600 for four to six people painted in two steps, including ComfyUI's queue |
| "The picture is taking too long" | The page waited 20 minutes. Pictures are made one at a time, so others may be first. **Retry** waits again if it is still being made |
| "The workflow made no image" | Add a Save Image or Preview Image node |
| "is not in API format" | Export the workflow with **Export (API)** |
| "The image prompt could not be written" | The *LLM* failed, not ComfyUI |

- **Out of graphics memory:** turn on **Free Ollama's graphics memory before painting**. If the
  log says "Could not unload the model", the LLM server is not Ollama or did not answer.
- **Poor pictures:** the default workflow is for SDXL checkpoints. Other model types need a
  workflow of their own.
- **A custom image server answers 404:** `/v1` is not added to its address automatically.

## `database is locked`

The app waits 10 seconds for a lock. After that the request fails with status 500, and the log
has the error.

1. Make sure that **only one** app uses the data folder. Look for an app started from source
   beside the container, or a second container.
2. Close database tools that have `global.db` or `campaign.db` open.
3. Keep the data on a local disk. SQLite's WAL mode does not work over network filesystems.
4. Restart the app.

Do not delete `-wal` or `-shm` files beside a live database. The `-wal` file can hold saved
data.

## Backup, restore and import

| Symptom | Cause and fix |
|---|---|
| A campaign is unavailable | Its database could not be opened or migrated. The log has the reason |
| "newer than supported version" | The database was used with a newer app. Upgrade the app |
| "made with a newer app version" | The same, for an import |
| "unexpected schema" | The database in the zip was changed by hand, or by a modified app |
| The upload is too large | Raise [`RPG_MAX_UPLOAD_MB`](configuration.md#rpg_max_upload_mb), and the proxy's limit |
| Mature content is off after an import | Intended. Turn it on under **Edit** |

[Setup](setup.md#backups) has the commands for full backups and restores.

### Going back after a migration

Copies made before migrations are in `data/backups/`, named `global_v<version>_<time>.db` or
`<slug>_v<version>_<time>.db`. What was played after the copy is not in it.

1. Stop the app and make a full backup.
2. Install the older app version. The current one would only migrate the copy again.
3. Put the copy in place of `global.db` or `campaigns/<slug>/campaign.db`. Move away the old
   file together with its `-wal` and `-shm` files.
4. Do this for **every** database that is too new for the older app, and start it.

These copies hold databases only, not pictures. Restoring a full backup is simpler if you have
one.
