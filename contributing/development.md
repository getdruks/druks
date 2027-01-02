# Develop Druks

This guide is for changes to Druks itself. The backend and Vite development
server operate on the host. Compose supplies isolated Postgres and Redis.

## Set up

Run these commands from the repository root.

```bash
docker compose -f deploy/compose.dev.yaml up -d
uv sync --locked --dev
cp druks.toml.example druks.toml
cp .env.example .env
python3 -c 'import base64, os; print(base64.b64encode(os.urandom(32)).decode())'
```

Paste the generated value into `DRUKS_SECRETS_KEY` in `.env`, then
initialize the development database.

```bash
uv run druks init-db
```

Settings reads `./druks.toml` from the current directory. The example uses
`[identity].mode = "none"`. The loopback dashboard has no authentication and
exactly one operator account. Your first visit creates this account.

To use `header` mode with the development server, set
`identity.mode = "header"` in `druks.toml`. Set `identity.header` in the same
file. Then send the header with a browser add-on or
`curl -H 'X-Edge-Email: you@example.com'`.

Use `druks_dev` for the server and `druks_test` for tests. Keep the test
database and Redis index separate from the server.

Start the backend on loopback.

```bash
uv run uvicorn druks.api.server:app --host 127.0.0.1 --port 8001
```

Start the worker in another terminal. It loads the installed apps and runs the
workflows, schedules and chat turns. The server sends it each request for an app, a
webhook, a service or `/mcp`. Without it, those requests answer 503.

```bash
uv run druks worker
```

Start Vite in a third terminal.

```bash
npm --prefix frontend ci
npm --prefix frontend run dev
```

Open the URL Vite prints. It forwards API traffic to the backend.

| Next task | Guide |
| --- | --- |
| Locate platform code | [Repository layout](../AGENTS.md#layout) |
| Change a table | [Database changes](database.md) |
| Run tests or check the proof app | [Verification](checks.md) |
| Run the Chat stack | [End-to-end tests](end-to-end.md) |
| Change the shared dashboard | [Frontend](../frontend/README.md) |
| Edit public docs | [Documentation](documentation.md) |
| Publish a version | [Release process](releasing.md) |

## Working with sandboxes

Backend tests mock most provider boundaries. For a real local sandbox, run
Drukbox on the host from its own checkout of
[getdruks/drukbox](https://github.com/getdruks/drukbox):

```bash
DOCKER_DEFAULT_IMAGE=ghcr.io/getdruks/druks/sandbox:latest DOCKER_SSH_USERNAME=druks make dev
```

Then set:

```toml
[sandbox]
service_url = "http://127.0.0.1:8000"
```

The token is a secret. Set `DRUKS_SANDBOX_SERVICE_TOKEN=dev-token` in `.env`.

`uv run druks doctor --sandbox` creates a real host. If you require a real
sandbox test, run this command. It is not part of the normal test suite.
