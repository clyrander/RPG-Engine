# Setup with Docker

[Documentation](index.md) · Next: [Local setup](local-setup.md) ·
[Configuration](configuration.md)

To run from source instead, see the [quick start](../README.md#quick-start).

## Install

Build from source, or use the prebuilt image. The rest of this page assumes the first way.

**Build from source.** You need Git and Docker with the Compose plugin.

```sh
git clone https://github.com/clyrander/RPG-Engine.git rpg-engine
cd rpg-engine
docker compose up -d --build
docker compose logs rpg-engine
```

**Or use the prebuilt image.** You need only Docker, and no copy of the repository:

```sh
docker run -d --name rpg-engine --restart unless-stopped \
  -p 127.0.0.1:8000:8000 --add-host host.docker.internal:host-gateway \
  -e RPG_COOKIE_SECURE=false -v rpg-engine-data:/app/data \
  ghcr.io/clyrander/rpg-engine:latest
docker logs rpg-engine
```

Both ways use the same volume, so never run them at the same time. See
[Prebuilt images](#prebuilt-images) for versions and upgrades.

Then:

1. Find the line `Setup token:` in the log. The token changes at every start until the
   account exists, so use the latest one.
2. Open `http://localhost:8000`. Use `localhost`, not `127.0.0.1`: they are different
   origins, and the app accepts only one.
3. Enter the token and choose a username and a password of at least 12 characters.
4. Choose a provider for the Dungeon Master, or skip it and use **Settings** later. For
   Ollama on the same computer, see [Local setup](local-setup.md).

Check the app at any time:

```sh
docker compose ps
curl http://localhost:8000/healthz     # {"status":"ok"}
```

## What docker-compose.yml does

| Part | Value | Why |
|---|---|---|
| Port | `127.0.0.1:8000:8000` | Only this computer can connect |
| `RPG_HOST` | `0.0.0.0` | The app must listen on all interfaces *inside* the container |
| `RPG_COOKIE_SECURE` | `false` unless set | Sign-in over plain HTTP |
| `RPG_PUBLIC_ORIGIN` | `http://localhost:8000` unless set | Must match the browser's address |
| `extra_hosts` | `host.docker.internal:host-gateway` | Reach services on the host, also on Linux |
| Volume | `rpg-engine-data` at `/app/data` | All persistent data |

`RPG_HOST`, `RPG_PORT` and `RPG_DATA_DIR` are fixed in the file. Compose reads the other
variables from the shell or from `.env` in the project folder, and the shell wins. No `.env`
is needed for local use. Apply changes with `docker compose up -d`.

> The app itself defaults to `RPG_COOKIE_SECURE=true`. If you use `docker run` over plain
> HTTP, pass `-e RPG_COOKIE_SECURE=false`. Do not use `--env-file` with a copy of
> `.env.example`: its `RPG_HOST=127.0.0.1` makes the container unreachable.

### Use another host port

Change the port mapping, and set the origin to match:

```yaml
    ports:
      - "127.0.0.1:9000:8000"
```

```sh
# .env
RPG_PUBLIC_ORIGIN=http://localhost:9000
```

### Home network over HTTP

Change the mapping to `"8000:8000"` and set `RPG_PUBLIC_ORIGIN` to the address you type in
the browser, such as `http://192.168.1.50:8000`. Keep `RPG_COOKIE_SECURE=false`. Passwords
and cookies are then sent unencrypted, so do this only on a network you trust. Docker's
published ports can bypass host firewalls such as ufw.

### HTTPS behind a reverse proxy

```sh
# .env
RPG_PUBLIC_ORIGIN=https://rpg.example.com
RPG_COOKIE_SECURE=true
RPG_TRUSTED_PROXIES=<address the app sees the proxy connect from>
```

The [README](../README.md#https-behind-nginx-proxy-manager) has the proxy settings for large
uploads and slow answers, and shows how to find the proxy's address. A proxy in another
container cannot use the host's `127.0.0.1`; put both on one Docker network.

## Persistent data

Everything is in `/app/data`, stored in the volume `rpg-engine-data`:

```text
global.db            account, sessions, settings, API keys, campaign list
campaigns/<slug>/    campaign.db, assets/scenes/, assets/avatars/
backups/             database copies made before migrations
trash/               deleted campaigns
tmp/                 temporary files, emptied at startup
```

Keep the whole folder on one local filesystem: campaigns are moved between `tmp/`,
`campaigns/` and `trash/` by renaming. Everything in `tmp/` is deleted each time the app
starts, so never keep files of your own there.

`docker compose down` keeps the volume. **`docker compose down -v` deletes it**, and every
campaign with it.

To use a folder instead, replace the volume with a bind mount such as
`./data:/app/data`. The container runs as root, so new files belong to root. Never let the
container and an app started from source use the same folder at the same time.

### Your own ambient sounds

Sounds are in `static/audio/`, outside the data volume. A local build copies those that
exist into the image. To change them without rebuilding, remove the `#` from this line in
`docker-compose.yml` and run `docker compose up -d`:

```yaml
      - ./static/audio:/app/static/audio:ro
```

File names are in [static/audio/README.md](../static/audio/README.md). The files are not part
of the data volume or of campaign exports, so back them up yourself. Anyone who can reach
the app can download them without signing in.

## Backups

**Keep full backups private.** `global.db` contains unencrypted API keys, the password hash
and the 2FA secret.

### Full backup

Stop the app first, so that the databases and their `-wal` files match:

```sh
docker compose stop
docker run --rm -v rpg-engine-data:/data:ro -v "$PWD":/backup python:3.14-slim \
  tar czf /backup/rpg-engine-backup.tar.gz -C /data .
docker compose start
```

Move the file out of the project folder afterwards. Git does not ignore it.

### Full restore

This **replaces all current data**. Keep a backup of it first.

```sh
docker compose stop
docker run --rm -v rpg-engine-data:/data -v "$PWD":/backup:ro python:3.14-slim \
  sh -c 'tar tzf /backup/rpg-engine-backup.tar.gz >/dev/null &&
         find /data -mindepth 1 -delete &&
         tar xzf /backup/rpg-engine-backup.tar.gz -C /data'
docker compose start
```

### One campaign

Use **Export** in the campaign list, and **Import** to restore. An import always creates a
new campaign, and one rated for adults becomes General. The file has the story, pictures,
private notes and the Dungeon Master's secrets, but no API keys.

Deleted campaigns stay in `trash/`. The README has a
[restore script](../README.md#backups-and-recovery). With Docker, stop the app and replace the
script's first line with:

```sh
docker compose run --rm -T rpg-engine python - data/trash/<folder> <<'EOF'
```

## Upgrade

Make a full backup, then:

```sh
git pull
docker compose up -d --build
docker compose logs --tail 50 rpg-engine
```

Databases migrate at startup, after a copy is saved in `backups/`. An older app refuses a
newer database, so going back requires the older data as well. See
[restoring a pre-migration copy](troubleshooting.md#going-back-after-a-migration).

## Prebuilt images

The release workflow publishes `ghcr.io/clyrander/rpg-engine` to GitHub Container Registry for
each `v*` tag. `latest` is the newest release. Use a fixed version, such as `:0.4a`, to choose
yourself when to upgrade. Images numbered `1.1.x` are older than `0.4a`, despite the higher
numbers.

These pages describe the source tree they are in, which may be newer than the latest release.
An older image refuses data that a newer app has used, so do not switch from a source build to
an image of an older version.

To upgrade a container started with `docker run`, make a full backup, but use
`docker stop rpg-engine` and `docker start rpg-engine` in place of the Compose commands. Then
run the lines below, and the `docker run` command from [Install](#install) again. The data
stays in the volume.

```sh
docker pull ghcr.io/clyrander/rpg-engine:latest
docker rm -f rpg-engine
```

To use the image with Compose instead, remove `build: .` from `docker-compose.yml` and set
`image:` to the published image. Start and upgrade it with `docker compose pull` and
`docker compose up -d`, without `--build`.
