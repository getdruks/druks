# Install runbook

Use this runbook to install Druks locally for a user. See [local setup](docs/start/local.md)
for the human guide and [deployment](docs/operate/deploy.md) for a server.

Do the steps in order. After each step, do its verification. If a verification
fails, stop. Report the failed step and its command output. Do not improvise a
fix. Do not continue the installation.

## 1. Preconditions

```bash
docker info --format '{{.ServerVersion}}'
docker compose version
```

Check that both commands succeed. If a command fails, stop. On macOS,
verify the [Docker setup](docs/start/local.md) before installation.
Keep port 8001 private. The local dashboard has no sign-in.

## 2. Install

```bash
curl -fsSL https://druks.ai/install.sh | bash
```

Check that the command exits with status 0. Its final output includes
`docker compose up -d` and a message that the stack is up. `~/druks` contains
`druks.toml`, `.env`, and `compose.yaml`. The configured harness root exists.

## 3. Services are up

```bash
cd ~/druks
docker compose ps
curl -fsS http://127.0.0.1:8001/health
```

Check that `docker compose ps` lists `web`, `worker`, `postgres`, `redis`,
`drukbox`, `drukbox-exchange`, and `drukbox-proxy` as up, and none of them
restarts. The health endpoint returns `{"status":"ok"}`.

## 4. Preflight

```bash
cd ~/druks
docker compose exec web druks doctor
```

Check that `druks doctor` exits with status 0. Each health check passes.
The Claude, Codex, and GitHub checks can show as pending (`○`). The operator
clears these checks in the browser.

## 5. Hand back to the operator

Report that the installation succeeded. Tell the operator to open
<http://127.0.0.1:8001> and [create an agent](docs/start/first-run.md).
Connect GitHub only for tasks that need it.
Use `docker compose exec web druks doctor --sandbox` to test a real container.

[Keep local Compose changes](docs/operate/overrides.md).
