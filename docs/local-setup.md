# Run everything on one computer

[Documentation](index.md) · [Setup](setup.md) · [Configuration](configuration.md) ·
[Troubleshooting](troubleshooting.md)

This guide runs the app, the LLM and the image generator on the same computer, without cloud
APIs. The internet is only needed to download software and models.

| Service | Role | Default port | Support |
|---|---|---|---|
| RPG Engine | The game | 8000 | |
| Ollama | Dungeon Master, summaries and image prompts | 11434 | Through its OpenAI-compatible API |
| ComfyUI | Pictures (optional) | 8188 | Built in |

LM Studio, llama.cpp and other servers work if they offer `GET /v1/models` and
`POST /v1/chat/completions`.

## 1. Choose how to run the app

Addresses are used by the app, not by your browser. Inside a container, `localhost` is the
container itself.

| App runs | Ollama address | ComfyUI address |
|---|---|---|
| From source | `http://localhost:11434/v1` | `http://localhost:8188` |
| Docker Compose | `http://host.docker.internal:11434/v1` | `http://host.docker.internal:8188` |
| Docker with host networking (Linux) | `http://localhost:11434/v1` | `http://localhost:8188` |

**From source is simplest**, as Ollama and ComfyUI can keep listening on `127.0.0.1` only:

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
.venv/bin/python -m app
```

For Docker, follow [Setup](setup.md#install). The included `docker-compose.yml` already maps
`host.docker.internal` to the host.

## 2. Set up the LLM

1. Install [Ollama](https://ollama.com/download) and download a model that fits your graphics
   card. Avoid Ollama's *cloud* models, which do not run on your computer.

   ```sh
   ollama pull <model>
   ```

2. Give it enough context. The app does not send a context size, so the server decides, and
   Ollama's default can be as low as about 4,000 tokens. The app's rules alone are about
   10,000 characters, and up to 24,000 characters of recent story are added, plus sheets, the
   summary and more. As a rough estimate, start with 16,384 tokens and use 32,768 for long
   campaigns or large parties. More context needs more memory.

   Then enter the same number under **Settings → Dungeon Master → Context size**, so that the
   app [fits its prompts](configuration.md#context-size) to it. That number does not change the
   server: Ollama's `/v1` API has no way to set the context size.

   If you start Ollama yourself:

   ```sh
   OLLAMA_CONTEXT_LENGTH=16384 ollama serve
   ```

   If it is a systemd service, run `sudo systemctl edit ollama.service` and add:

   ```ini
   [Service]
   Environment="OLLAMA_CONTEXT_LENGTH=16384"
   ```

   ```sh
   sudo systemctl daemon-reload
   sudo systemctl restart ollama
   ```

   Ollama's [context length](https://docs.ollama.com/context-length) page covers its desktop
   app.

3. Check the server and the model:

   ```sh
   curl http://localhost:11434/v1/models
   curl http://localhost:11434/v1/chat/completions \
     -H "Content-Type: application/json" \
     -d '{"model": "<model>", "messages": [{"role": "user", "content": "Say hello"}], "stream": false}'
   ollama ps
   ```

   `ollama ps` shows the context in use, and whether the model fits on the graphics card.

## 3. Set up ComfyUI (optional)

1. Install [ComfyUI](https://github.com/comfyanonymous/ComfyUI) and put an SDXL checkpoint in
   its `models/checkpoints/` folder. The app's default workflow is made for SDXL. With the
   default prompt translator, an Illustrious or other Danbooru-compatible one is recommended.
2. Start it from its folder with `python main.py`.
3. Check that it lists the checkpoint:

   ```sh
   curl http://localhost:8188/models/checkpoints
   ```

For a workflow of your own, see
[ComfyUI workflow](configuration.md#comfyui-workflow). ComfyUI's partner nodes use online
services, so leave them out to stay local.

## 4. Docker only: let the container reach the host

Skip this if the app runs from source. On Linux, a service that listens only on `127.0.0.1`
cannot be reached through `host.docker.internal`. Docker Desktop can usually reach such
services, so run the check below first.

- **Ollama:** set `OLLAMA_HOST=0.0.0.0:11434` in the same way as the context length above, and
  restart it.
- **ComfyUI:** start it with `python main.py --listen 0.0.0.0`.

> Neither service asks for a password by default, and `0.0.0.0` opens them to your whole
> network. Block ports 11434 and 8188 from other computers in your firewall, but allow
> Docker's networks. Never forward these ports from the internet.

Check from **inside** the container:

```sh
docker compose exec rpg-engine python -c "import urllib.request as u; print(u.urlopen('http://host.docker.internal:11434/v1/models', timeout=5).read(300))"
docker compose exec rpg-engine python -c "import urllib.request as u; print(u.urlopen('http://host.docker.internal:8188/models/checkpoints', timeout=5).read(300))"
```

### Alternative on Linux: host networking

The container then shares the host's network, so Ollama and ComfyUI can stay on `127.0.0.1`.
Run this instead of the Compose service, never beside it, as both use the same data:

```sh
docker compose build
docker compose down
docker run -d --name rpg-engine-host --network host --restart unless-stopped \
  -e RPG_HOST=127.0.0.1 -e RPG_COOKIE_SECURE=false \
  -v rpg-engine-data:/app/data rpg-engine:local
docker logs rpg-engine-host
```

### If Ollama or ComfyUI also runs in a container

Put it on the app's network and use its container name as host:

```sh
docker network connect rpg-engine_default ollama
```

For a container named `ollama`, the address is `http://ollama:11434/v1`. The service must
listen on `0.0.0.0` inside its container. This repository has no Compose services for Ollama
or ComfyUI.

## 5. Connect the services in the app

Open `http://localhost:8000` and finish the setup wizard, or use **Settings**.

**Dungeon Master**

1. In the wizard, choose **Ollama on this server**. It fills in `http://localhost:11434/v1`.
   **With Docker Compose, change that** to `http://host.docker.internal:11434/v1`. On the
   Settings page, choose **Custom (OpenAI-compatible)**, and enter the address under
   **Custom provider**.
2. Save, press **Load model list** and choose the model. Ollama needs no API key.
3. Press **Test connection**. In the wizard it saves what you have entered; on the Settings
   page, save first.
4. If replies often break the format, turn on **Ask for JSON replies** under **Custom
   provider** in Settings, save and test again. Turn it off if the server does not accept it.

**Scene images**

1. Choose **ComfyUI**, enter its address from the table above and save.
2. Press **Load model list**, choose the checkpoint and save.
3. If Ollama and ComfyUI share a graphics card, turn on **Free Ollama's graphics memory before
   painting** in Settings. Ollama's models are unloaded once the image prompt is written, so
   the next answer takes longer.

**Image prompt translator:** leave its model empty to use the Dungeon Master's. If you choose a
model, set its provider to **Custom**, as OpenRouter is preselected.

## 6. Verify the whole chain

| Check | Expected |
|---|---|
| `curl http://localhost:8000/healthz` | `{"status":"ok"}` |
| **Load model list** under Dungeon Master | Your Ollama models |
| **Test connection** | "It works." |
| **Load model list** under Scene images | Your checkpoints |
| Play a turn | An answer without a note about its format |
| **Illustrate** below the turn | A picture |

The first turn takes longer, as the app also asks for a
[secret plot](architecture.md#the-hidden-dm-notebook).

To confirm that nothing uses the cloud, check that no provider in use is OpenRouter and play a
turn with the network disconnected. The pages load no fonts or scripts from other hosts.

## Limitations of local models

- **JSON is only requested in the prompt by default.** **Ask for JSON replies** in Settings also
  sends `response_format`, if your server accepts it.
  Small models may break the format, and the turn's state changes are then
  [not saved](troubleshooting.md#the-llm-returns-broken-json).
- **The context size cannot be set in the app.** Set it in the LLM server. **Context size** in
  Settings only tells the app what the server is set to. Temperature, Top P and a limit for
  replies are sent if you fill in the
  [generation settings](configuration.md#generation-settings).
- **Fixed timeouts.** The app waits 300 seconds for an LLM answer, and as long for ComfyUI, or 600 for a scene with four to six people that is painted in two steps.
- **Answers are not streamed.** The text appears when the whole answer is ready.
- **One custom LLM address.** The Dungeon Master and the prompt translator can use different
  models, but not two different custom servers.
- **Unloading is for Ollama only.** It uses Ollama's own API. LM Studio and llama.cpp keep
  their models in memory.
- **No ComfyUI login.** The app cannot send credentials to ComfyUI.
