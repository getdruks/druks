# AGENTS.md

Druks runs durable agent apps on DBOS and Postgres. It owns workflow execution,
persisted state, events, gates, webhooks, sandbox access, and the shared
dashboard. Apps can be YAML files or Python packages. Python packages register
through the `druks.apps` entry point. `software_factory` is the bundled reference app for
coding work through GitHub pull requests.

## Read map

Start with `README.md`. Use `docs/docs.json` to find the page for a task.

- Product overview, first run and local installation — `docs/start/`
- Daily work and Software Factory policy — `docs/use/`
- Service cards — `docs/services.md` and `docs/services/<provider>.md`
- Provider events, workflow examples and Python methods — `docs/events/`,
  `docs/recipes/` and `docs/clients/`. For MCP, start at `docs/connect-your-agent.md`.
- Workflow lifecycle and replay — `docs/build/recovery.md`
- Manifest files — `docs/manifest-files.md`, `docs/build/agent-file.md` and `docs/build/yaml/`
- Python contracts — `docs/build/python/imports.md` and `docs/build/python/`
- App pages — `docs/druks-ui.md` and `docs/build/ui/`
- Channel output — `docs/build/channels/`
- Settings and deployment — `docs/configuration.md` and `docs/operate/`
- Failure diagnosis — `docs/fix/`
- Backend setup and checks — `contributing/development.md` and `contributing/checks.md`
- Migration head — `alembic heads`
- Shared SPA — `frontend/README.md`
- Review checklist — `.druks/software_factory/review.md`

For app-surface changes, inspect the proof app at
`backend/tests/druks-field_notes/` and its tests as well as the author guide.

## Architectural boundaries

- Keep platform and app ownership explicit. Keep GitHub issue, branch, PR, and
  coding-agent policy in `software_factory`, not in Druks core.
- Describe durability precisely. Druks reuses completed durable checkpoints
  during replay. An interrupted operation can run again. Do not imply
  arbitrary-line resume or exactly-once external side effects.
- Derive `Run.state` from DBOS workflow status. Do not add a second writable state mirror.
- Send every call to DBOS through `druks/durable/engine.py`. `druks worker` launches DBOS
  and runs every workflow and schedule. `web` and the `druks` commands are DBOS clients: a
  start enters a queue, and a read of what DBOS pickled raises `WorkerOnlyError`. So does
  `engine.apply_schedules`: `web` enqueues the task `core.apply_schedules`.
- `web` loads no installed app, and each read of `druks.registry` raises there. Describe an
  app, a workflow or a service from `Catalog`. A platform route that runs what an app or a
  service defines gets `@served_by_worker` on a router with `route_class=WorkerAwareRoute`:
  `web` forwards it before its dependencies run. `druks.api.server` lists the prefixes that
  `web` forwards whole.
- Import the public concern namespaces in `docs/build/python/imports.md`.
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
- Platform modules that implement the author API must stay independent of
  app packages. Within those modules, limit Druks imports to
  `druks.accounts`, `druks.workflows`, `druks.workspaces`, `druks.events`,
  `druks.signals`, `druks.db`, `druks.schemas`, `druks.prompts`, `druks.durable`,
  `druks.apps`, `druks.ui`, `druks.webhooks` and the built-in platform apps
  `core`, `chat` and `skills`. For imports in an app, use the public imports guide.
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
- To run a class, read the registry. To describe what is installed, read its record in the
  catalog: `await Catalog.current(session)`, or `Catalog.for_run` for a run. A builder of a
  query takes the catalog as a parameter. ruff bans the registry, and
  `test_catalog_guards.py` names each module that reads it with what it runs there. When you
  add a public name to a class that an app declares, give it a field in
  `druks/catalog/records.py`, or name it in that test as left out.
- A workflow, an instruction, a bot, a page, and a browser session of an app package
  or an App file belong to an `App`, which holds them: `app.workflows`, `app.instructions`, `app.bot`, `app.page_routes`, and
  `app.browser_sessions`. None of them exists without an `App` class, in the tests
  too. Ask the app (`app.workflows.all()`). A service, a webhook, and a channel belong to the installation, so
  each keeps a registry of its own in `druks.registry`. `workflow_registry` and
  `instruction_registry` give the workflow and the instructions of a Workflow file, and
  the workflow of a Watcher file. They read them from the `Definitions` of the release, and
  nothing of a file registers in them. Such a workflow has no app, and every account can
  use it.
- Druks UI shows data and acts on an app's own records. Do not rebuild the
  screens or the settings of a connected service in app pages or app settings.
  The app's Bot changes the service through its API. See "What pages are for"
  in `docs/druks-ui.md`.

## Layout

- **Backend:** `backend/druks/` contains FastAPI, DBOS, SQLAlchemy 2.0,
  Pydantic v2, and bundled apps.
- **Migrations:** `backend/druks/migrations/` contains platform Alembic migrations.
- **Catalog:** `backend/druks/catalog/` contains the records that describe the apps, the
  workflows, the services and the tools of an installation. Druks writes them at its start,
  and the platform reads them from the database.
- **Manifest files:** `backend/druks/manifests/` checks all six kinds and loads
  App, Workflow, Step, Service and Watcher files. `Agent.load_files` in
  `backend/druks/agents/` loads Agent files. The files are the rows of a release in
  Postgres (`backend/druks/catalog/`). `druks apps install` and a save make a release.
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
  sandbox image inputs. The public runbook is `docs/operate/deploy.md`.
- **Documentation:** `docs/` contains the public site. Contributor guides live in `contributing/`.
- **CI:** `.github/workflows/` contains PR checks and the release-image build.

## Verification

Run the applicable gates in `contributing/checks.md`. Start the development
services as described in `contributing/development.md`. For a public API
change, install and exercise the Field Notes proof app. For Chat end-to-end
tests, use `contributing/end-to-end.md`. The pull request workflows in
`.github/workflows/` define the CI checks.

Before pushing, run `druks-house-rules check --base origin/main`.

## Commits

Use `<linear-ticket> -- <commit-msg>` for each commit message, for example
`DRU-547 -- Deliver GitHub MCP to review workspaces`. If no Linear ticket
exists, use only `<commit-msg>`. Do not add an issue or pull request number.
GitHub adds the pull request number.

Keep each pull request to a single commit. On every revision, fold the change
into that commit with `git commit --amend`, then `git push --force-with-lease`.
Do not add a second commit to squash later.

## Documentation discipline

1. Name the reader and the question that changed. If no reader action or
   contract changed, leave the public guides alone.
2. Read the owning page in full. Search the site for the same fact and its
   previous name. Rewrite the answer in place. Remove other explanations.
3. Give each page one job. A chooser links to answers. A procedure ends at
   an observable result. A reference describes one object. A diagnosis starts
   with a symptom. Move a second task to its owner. Never append a change log.
4. Keep one working example. Put a warning before a risky step. Delete any
   sentence that repeats a heading, example, table or adjacent sentence.
5. Give a service one row in `docs/services.md`. List its slug and sandbox
   host in `docs/connect/hosts.md`. Keep setup and grants on the provider
   page. Link related recipes, events and client methods there. Keep provider
   details out of shared guides. Link upstream for vendor API payloads.
6. Verify claims against current code and tests. Distinguish platform behavior,
   included apps and examples a reader can build. Keep manual test reports
   in the pull request.
7. Read each phrase in context, from sidebar to result. Group choices that
   answer the same question. Name who can act and what they already need.
   Check link text against the destination. Follow the next link as that
   reader and remove any implied step that belongs to a different path.
8. Update navigation, product links and this read map when their targets move.
   Run the checks in `contributing/documentation.md`.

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
