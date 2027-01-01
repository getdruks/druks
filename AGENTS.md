# AGENTS.md

Druks runs durable agent apps on DBOS and Postgres. It owns workflow execution,
persisted state, events, gates, webhooks, sandbox access, and the shared
dashboard. Apps are standalone Python packages. They register through the
`druks.apps` entry point. `software_factory` is the bundled reference app for
coding work through GitHub pull requests.

## Read map

Start with `README.md`, then read only the material relevant to the task:

- Workflow lifecycle, state, replay, or recovery: `docs/concepts.md`
- App contracts or the public author surface: `docs/writing-an-app.md`
- Agent, App, Workflow, Step, Service, or Watcher files: `docs/manifest-files.md`
- App pages, blocks, values, fields, actions, and liveness: `docs/druks-ui.md`
- Configuration or environment variables: `docs/configuration.md`
- A service of Druks, its setup, and what its sign-in permits: `docs/services.md`
  and the page of its provider in `docs/services/`
- Local install and operations: `docs/full-local.md`
- Remote deployment: `docs/deployment.md`
- Failure diagnosis: `docs/troubleshooting.md`
- Backend contribution, migrations, or verification: `docs/development.md`
- Migration head: `alembic heads`, not a scan of `backend/migrations/versions/`
- Shared SPA work: `frontend/README.md`
- Documentation navigation and audience ownership: `docs/index.md`
- The checklist and craft gate every change is held to: `.druks/software_factory/review.md`.

For app-surface changes, inspect the proof app at
`backend/tests/druks-field_notes/` and its tests as well as the author guide.

## Architectural boundaries

- Keep platform and app ownership explicit. Keep GitHub issue, branch, PR, and
  coding-agent policy in `software_factory`, not in Druks core.
- Describe durability precisely. Druks reuses completed durable checkpoints
  during replay. An interrupted operation can run again. Do not imply
  arbitrary-line resume or exactly-once external side effects.
- Derive `Run.state` from DBOS workflow status. Do not add a second writable state mirror.
- Import the public concern namespaces documented in `docs/writing-an-app.md`.
  Do not import Druks internals.
- Keep backend app discovery in runtime packaging. Keep shared-dashboard app UI
  registration in the frontend build. Keep standalone `dist/` delivery separate.
- Keep generic agent, harness, workspace, sandbox, event, gate, webhook, and
  settings plumbing in Druks. Keep domain-specific policy in the app.
- One Druks installation serves one organization. Execution defaults and instruction
  overrides are shared. Accounts own credentials, personal preferences, and run
  attribution. Do not add personal execution defaults. The one exception is the
  subscription that a person chooses for their own chats with Chat,
  `Account.chat_subscription`.
- Grow the author surface by parameter, not by namespace. If the SDK lacks a
  capability, widen the primitive that owns it. Add a keyword argument or a
  method to the class that holds the data. Do not add a namespace, facade,
  context object, or one-use helper module.
- When the platform already has the object, use it. Do not wrap it in a new class
  or copy it into an app. A sign-in is a `Connection`: a run can be about it, and
  no app keeps a record of it.
- Do not import an app from an author-surface module. Import only
  `druks.accounts`, `druks.workflows`, `druks.workspaces`, `druks.events`,
  `druks.signals`, `druks.db`, `druks.schemas`, `druks.prompts`, `druks.durable`,
  `druks.apps`, `druks.ui`, and `druks.webhooks`. A reference to `druks.build` or another app in these modules
  inverts the platform. The builtin apps `core`, `chat`, and `skills` are platform
  code, so these modules can import them.
- Internal code takes `session: AsyncSession` as a required parameter. Only
  author code and the seams that bind the registry read `druks.db.db_session()`;
  ruff's banned-api names the seams in `pyproject.toml`.
- Derive liveness from run state. Do not mirror it in a column. Store an external
  outcome after its owner announces it. Do not infer that outcome from run
  lifecycle. A merge can occur after Druks stops the related run.
- Use `@step` to mark a replay checkpoint, not an expensive call. On replay the body
  re-executes from the top and completed steps return cached results, so code outside a
  step runs again. Moving the boundary changes correctness, not performance.
- Store transient live state and mutual exclusion in Redis, keyed by run id.
  Do not give either one a durable column, row lock, or in-process lock.
- Do not add a store before something reads it.
- Route a workflow cadence or pause through its schedule overrides. Do not use a
  settings column for this purpose.
- Use one canonical name and shape for each contract. Fail loudly on every other shape.
- A managed service differs from a self-hosted one only in configuration: a URL,
  a key, or a verifier. Any manager that serves the same routes and publishes a
  JWKS works. The docs describe Druks as an operator runs it: the
  `[services.<slug>]` table and the Connections page. They name no manager.
  A service declares how it authenticates in a nested `Authentication`, found
  by name like `Settings`. It names its methods as instances from
  `druks.services.auth` under fixed names: `api_key`, `jwt`, `oauth`,
  `sign_in`. A kind owns its credential; `Settings` holds the rest. An install
  stores the service's own grant, a vault row with no account; a service
  acts with one method at a time. A service never asks `is_managed()`; the manager seams do: the
  OAuth client, the configuration sync, resources, and webhooks.
- Write each access rule once, on its owner. The model of a thing says which accounts see
  it, in `is_visible_to`, and its reads and lists use that rule. `Account.can_*` says what
  an account can do. A gate of a route, a `require_*` dependency, turns a refusal into a
  404 or a 403. The gates that more than one package uses are in
  `druks.teams.dependencies`. A new platform read with an id in its path gets a gate, or
  its own check goes on the list in `test_auth_boundary.py`.
- Do not type-switch over a typed stream in app code. When a projection needs
  ordering or anchoring, grow the SDK primitive instead of an `isinstance` chain.
- Put only identity and facts in a read-side field. Keep UI wording in the app pages.
- Give a shared resource one global registry. When a second
  consumer needs a different answer, add a scoping axis. Do not add one in anticipation.
- Keep the app registry in `druks.registry`, below the author namespaces. Internal code
  imports it from there, never through an author namespace's package. `druks.apps`
  loads no models, so that every layer can import it. A method of `App` that reads the
  database imports what it needs when it runs.
- A workflow, an instruction, a bot, a page, and a browser session of an app package
  or an App file belong to an `App`, which holds them: `app.workflows`, `app.instructions`, `app.bot`, `app.page_routes`, and
  `app.browser_sessions`. None of them exists without an `App` class, in the tests
  too. Ask the app (`app.workflows.all()`) or the object that holds the name
  (`run.workflow`). A service, a webhook, and a channel belong to the installation, so
  each keeps a registry of its own in `druks.registry`. So do the workflow and the
  instructions of a Workflow file, and the workflow of a Watcher file:
  `workflow_registry` and `instruction_registry`. Such a workflow has no app,
  and every account can use it.
- Druks UI shows data and acts on an app's own records. Do not rebuild the
  screens or the settings of a connected service in app pages or app settings.
  The app's Bot changes the service through its API. See "What pages are for"
  in `docs/writing-an-app.md`.

## Layout

- **Backend:** `backend/druks/` contains FastAPI, DBOS, SQLAlchemy 2.0,
  Pydantic v2, and bundled apps.
- **Migrations:** `backend/druks/migrations/` contains platform Alembic migrations.
  `backend/druks/app_server/migrations/` contains those of the apps database.
- **Manifest files:** `backend/druks/manifests/` contains the check, the loader, and
  the runtime of App, Workflow, Step, Service, and Watcher files, and the check of
  Agent files. `Agent.load_files` in `backend/druks/agents/` loads an Agent file. An
  installation keeps its files in `<DRUKS_DATA_DIR>/manifests/`.
- **App server:** `backend/druks/app_server/` contains the server of
  `druks apps serve`, which loads the apps in a process with no DBOS and answers
  the signed requests of core. `routes.py`, `webhooks.py`, `pages.py`, `inbox.py`, and
  `events.py` run in `web`. `api.py`, `deliveries.py`, `reads.py`,
  `subscribers.py`, and `settings.py` are their other side, in the app server.
  Neither side imports the other. `runs/` contains the run of a workflow body.
  `install/` contains the install: core starts a new app server, gives it the
  manifest files, changes the tables, and moves the running `web` to it.
  `docs/deployment.md` describes it.
- **Services:** `backend/druks/services/` contains the base that every service
  shares and one package for each service of Druks, such as
  `backend/druks/services/github/`. A package holds the card of the service in
  `services.py`, its client in `client.py`, and its webhooks in `webhooks.py`.
  A service can ship Watcher files in `watchers/*.yaml`. Setup enables each
  service with a `watchers/` directory in a new `druks.toml`.
  When a provider has more than one service, the package of the provider holds
  what they share: the sign-in, the request, and the errors, as
  `backend/druks/services/google/` does. A service package then holds only what
  is its own. Druks loads a package only when an enabled app imports it, or a
  manifest file or `druks.toml` names it. A library that only one service needs
  is an extra in `pyproject.toml`, with the same name as the service's slug.
- **Tests:** `backend/tests/` contains the pytest suite backed by real Postgres.
- **Proof app:** `backend/tests/druks-field_notes/` contains the independently
  packaged proof app.
- **Frontend:** `frontend/` contains the React 19 and Vite shared SPA. The
  backend image includes its repository-root `dist/` output.
- **Calls server:** `druks-calls/` contains `calls`, the Pipecat program that
  carries phone calls, with its own `pyproject.toml` and lock. Its image builds
  from `deploy/calls/` and has its own release workflow.
- **Deployment:** `deploy/` contains Compose files, Caddy configuration, and
  sandbox image inputs. The public runbook is `docs/deployment.md`.
- **Documentation:** `docs/` contains the public and contributor guides.
- **CI:** `.github/workflows/` contains PR checks and the release-image build.

## Verification

Backend tests need Postgres on `localhost:5432` with user and password `druks`, and
the `druks_test` database. `DRUKS_TEST_DATABASE_URL` overrides it —
`DRUKS_DATABASE_URL` is the runtime's and the suite never reads it. DBOS
integration tests also read `DRUKS_TEST_PG`. Start the development database
with:

```bash
docker compose -f deploy/compose.dev.yaml up -d
```

Run the backend gates:

```bash
uv run ruff check backend druks-calls
uv run ruff format --check backend druks-calls
uv pip install -e backend/tests/druks-field_notes
uv run pytest backend/ -n auto --maxprocesses=8 --dist worksteal
```

The suite collects the proof app, so `pytest backend/` fails at collection
until that editable install has run. `-n auto --maxprocesses=8` runs one pytest-xdist worker per
CPU, up to eight, and each worker gets its own database and Redis index (see
`docs/development.md`). Leave `-n` off to debug one test.

Before you push, run `druks-house-rules check --base origin/main`. Druks runs
the same check on every pull request and posts it as the `druks-house-rules`
check. Install the command with
`uv tool install git+https://github.com/getdruks/druks-house-rules@v0.2.0`.

If the public app surface changed, also install and exercise the proof
app as described in `docs/development.md`.

Run the frontend gates:

```bash
npm --prefix frontend run lint
npm --prefix frontend test
npm --prefix frontend run build
```

Run the end-to-end lane against the stack that
`frontend/e2e/install-stack.sh` installs. `docs/development.md` describes a
local run:

```bash
npm --prefix frontend run test:e2e
```

Run the calls server's tests from `druks-calls/`:

```bash
uv run --locked pytest
```

The PR workflows in `.github/workflows/on-pull-request-*.yml` are the source of
truth for CI, including the proof-app install phase.

## Commits

Use `<linear-ticket> -- <commit-msg>` for each commit message, for example
`DRU-547 -- Deliver GitHub MCP to review workspaces`. If no Linear ticket
exists, use only `<commit-msg>`. Do not add an issue or pull request number.
GitHub adds the pull request number.

Keep each pull request to a single commit. On every revision, fold the change
into that commit with `git commit --amend`, then `git push --force-with-lease`.
Do not add a second commit to squash later.

## Documentation discipline

- Put product behavior, setup, operations, troubleshooting, and app author
  contracts in the appropriate public guide. Keep this file limited to task
  routing, architectural boundaries, and contributor rules.
- Link to one canonical explanation instead of copying it into multiple pages.
- Document a service on the page of its provider in `docs/services/`, and give
  it one row in `docs/services.md`. `configuration.md`, `manifest-files.md`, and
  `writing-an-app.md` explain each mechanism once and link to the service pages.
  Do not add a section, a list entry, or an example to them for one service.
  Link to the reference of the provider's API. Do not describe that API again.
  A manual check of a change goes in the pull request, not in the docs.
- Make sure that behavioral claims match current source and focused tests. Distinguish
  framework capabilities from `software_factory` behavior and guarantees from policy.
- If contributor routing, repository structure, commands, or an architectural
  invariant changes, update this file.

## Style

- Make the minimum change that solves the problem. No speculative abstractions,
  configurability, or error handling for impossible cases. Each changed line
  must trace to the request. Do not improve adjacent code.
- Comments explain a non-obvious *why*—a constraint, invariant, or workaround—not
  what the next line does. Do not add section-divider banner comments.
- If the signature and body do not make a contract obvious, add a class, module,
  or function docstring.
- Exception classes live in the package's `exceptions.py` and subclass
  `DruksError`, not in contracts or models.
- Keep forward-looking notes in the issue tracker, not in source comments.
