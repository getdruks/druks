---
title: "Add a Python app to the Docker image"
sidebarTitle: "Compose overrides"
---

The installer keeps `~/druks/compose.override.yaml` and loads it last. It replaces `compose.yaml`, `compose.docker-sbx.yaml` and `caddy/Caddyfile` on each run.

## Package the app

Build a wheel from the project directory on the host. Use [Night Watch](/writing-an-app) for a Python app or [refund-reviews](/build/yaml/python) for an App file with Python code.

```bash
mkdir -p ~/druks/appimage
uv build --wheel --out-dir ~/druks/appimage
```

Keep one version of the wheel in that directory. Create `~/druks/appimage/Dockerfile`.

```dockerfile
ARG DRUKS_TAG=latest
FROM ghcr.io/getdruks/druks:${DRUKS_TAG}
COPY *.whl /tmp/
RUN uv pip install --python /app/.venv/bin/python /tmp/*.whl
```

## Use the image

Merge this block into `~/druks/compose.override.yaml`. The build uses the same Druks release as the installer. `web` serves the app and `worker` runs its workflows, so both need the image.

```yaml
services:
  web: &apps
    image: druks-with-apps
    build:
      context: ./appimage
      args:
        DRUKS_TAG: ${DRUKS_TAG:-latest}
  worker: *apps
```

Let active runs finish. Build the image.

```bash
cd ~/druks
docker compose build web worker
```

- **Python app** — Run `docker compose run --rm web druks check app night_watch`. Look for `night_watch: ok`.
- **App file with Python code** — [Check the YAML file](/build/check), copy it to the [manifests directory](/operate/install-files#on-your-computer-or-server) and run `docker compose run --rm web druks init-db`.

Start new containers with the image.

```bash
docker compose up -d web worker
docker compose ps web worker
```

Check that both are running. Open the app in the dashboard. Rebuild the image when the package or Druks release changes.
