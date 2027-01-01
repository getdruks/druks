---
title: "Configuration"
description: "Configure deployment settings, access control, traces, harnesses, services, sandboxes, notifications, MCP servers, and skills."
icon: "settings"
---

Druks has two authored configuration planes. Use `druks.toml` for process and
deployment topology. Use the dashboard for operator choices that can change
without replacing the process.

| Plane | Examples | Stored in |
| --- | --- | --- |
| Deployment | installation timezone, identity, ingress, Drukbox | `~/druks/druks.toml` |
| Dashboard | personal timezone, the GitHub connection, harness and tracker credentials, workflow and instruction overrides, MCP servers, skills | Postgres |

The installer creates the deployment `.env` from `druks.toml`. Compose, Druks,
and Drukbox consume this build artifact. Edit `druks.toml`. Then run the
installer again to apply changes. `druks setup` creates `.env` but does not
restart services.

Do not edit `.env`, with one exception. Its last section holds the
[secrets](#secrets). The installer keeps that section.

The file location determines its format. Repository files such as
`.druks/software_factory/config.yml` use YAML. Operator files on the host use
TOML because the installer must create the environment without value changes.
These files share no keys or readers.

`druks.toml` is the authority for authored process configuration. Druks reserves
environment variables for infrastructure that Compose injects, such as database,
Redis, data, and container paths.
[`.env.example`](https://github.com/getdruks/druks/blob/main/.env.example) is the
host-run development template for that environment plane.

## Deployment file

`druks.toml` has one table per operator concern:

| Table | Purpose |
| --- | --- |
| `[identity]` | Browser identity mode and header or JWT verification inputs |
| `[manager]` | Manager credentials and optional sign-in endpoints for `/mcp` |
| `[urls]` | Dashboard callback base URL, public webhook hostname, and the URL of `/mcp` that a box dials |
| `[apps.<name>]` | An app switched off in this installation |
| `[services.<slug>]` | Service credentials managed by deployment configuration, or a service switched on or off |
| `[paths]` | Host data and harness configuration paths |
| `[sandbox]` | Drukbox provider, default machine, service URL, image override, registry host and user name, and the proxy and issuer addresses |
| `[sandbox.machines.<name>]` | A [machine](#machines) that boxes run on: a provider and an optional size |
| `[sandbox.<provider>]` | Provider environment passed through to the remote stack |
| `[browser]` | Browser egress proxy scope and timezone |
| `[traces]` | The OTLP endpoint that takes the [traces](#traces) |
| `[providers.anthropic]` | The Claude sign-in method the installation offers |
| `[providers.<id>]` | A [configured provider](#configured-providers): a provider of **Add provider** and the model that the installation runs on its key |
| `[env]` | Additional deployment environment settings rendered verbatim |

A blank string means unset. The installer omits it from `.env`. Use `[env]` for
settings without another `druks.toml` home, including additional `DRUKS_*`
settings. The installer reports a key that it already owns as a configuration
gap. It keeps the canonical value.

`[sandbox.<provider>]` accepts the variables that
[Drukbox](https://github.com/getdruks/drukbox) documents. Druks does not enumerate
providers. `docker` and `exe` select shape-specific first-write templates. Every
other provider name selects the generic remote shape. Drukbox validates it.

The installer renders the table of `[sandbox].provider` and the table of each
provider that a [machine](#machines) names. It reports every other provider
table as a configuration gap. It never renders `[sandbox.docker]`: Drukbox's
docker provider gets its environment from the defaults in `deploy/compose.yaml`.

Use repeatable `druks setup ... --set key.path=value` arguments for explicit
scripted writes.

## Secrets

`druks.toml` holds no secret. The secrets of Druks are `secrets_key`,
`database_url`, `apps_database_url`, `redis_url`, `manager.token`, `sandbox.service_token`, `browser.proxy`, and
`traces.headers`. Druks takes each one from an environment variable. The name is
`DRUKS_` and the key path, with `_` for each dot: `DRUKS_SECRETS_KEY`,
`DRUKS_SANDBOX_SERVICE_TOKEN`. Druks does not start when `druks.toml` holds a
secret.

### Secrets of an installation

The installer keeps the secrets in the last section of `~/druks/.env`:

| Variable | Reader | From |
| --- | --- | --- |
| `DRUKS_SECRETS_KEY` | Druks | The installer. The [vault key](#credential-custody-and-secrets-at-rest) |
| `DRUKS_SANDBOX_SERVICE_TOKEN`, `SERVICE_TOKENS` | Druks, Drukbox | The installer. One token, under the name of each reader |
| `DRUKS_POSTGRES_PASSWORD` | Postgres, and the database URLs that Compose builds | The installer |
| `SECRETS_KEY` | Drukbox | The installer. The Drukbox key |
| `REGISTRY_PASSWORD` | Drukbox | You, for private sandbox images |
| `DRUKS_BROWSER_PROXY` | Druks | You, for a browser egress proxy |
| `DRUKS_BROWSER_PROXY_ADDRESS` | Drukbox | You, for a browser egress proxy on a private address. See [Browser profiles](#browser-profiles) |
| `DRUKS_TRACES_HEADERS` | Druks | You, for the headers that your [trace collector](#traces) requires |
| `DRUKS_DATABASE_URL`, `DRUKS_REDIS_URL` | Druks | You, only for a database or a Redis that Compose does not run |
| A provider secret, for example `EXE_API_TOKEN` | Drukbox | You |

The installer makes its secrets one time and does not change a value that is
there. It keeps each line of the section when it renders `.env` again. To set a
secret that only you know, add its line to the section. The local shape needs no
secret from you.

Druks does not enumerate providers. Put a plain provider variable in
`[sandbox.<provider>]` and a provider secret in the secrets section. The
installer reports a variable that is in both places. It moves a known secret
that it finds in `druks.toml` to the section. `druks setup ... --set` also sets
one there.

Apply a changed secret with `docker compose up -d`. The exception is
`DRUKS_POSTGRES_PASSWORD`: Postgres uses it only when it creates the database.

`.env` is the only copy of these secrets. When you move or recover an
installation, preserve it.

### Secret files

Druks can also read a secret from a file, for a platform that delivers secrets
as files. Set `DRUKS_SECRETS_DIR` to the directory, for example a mounted
`/run/secrets`. The file name is the key path: `secrets_key`, `redis_url`,
`sandbox.service_token`. Druks does not start when a secret is in the
environment and in a file. The installer does not use files.

A file can also set a `Secret` field of an app's settings. Name the file
`apps.<app>.<field>`, for example `apps.field_notes.sync_token`. When the file
exists, its content is the value.

The app settings form shows the field as **Managed by configuration**. Nobody can
change or clear it there. When the file is absent, the field keeps the value
that an admin saved, or stays unset. Plain fields of app settings stay on the
dashboard. Druks reads the files at startup. Restart Druks after a change.

Druks does not start when a file `apps.<app>.<field>` names one of these:

- An app that is not installed or not enabled.
- A field that the app does not declare.
- A field that is not a `Secret`.
- `enabled`: only `[apps.<name>] enabled` in `druks.toml` switches an app on or
  off.

The error names the file. When the app's settings refuse a value, the read of the
settings fails with an error that does not show the value.

A file `providers.<id>.api_key` holds the key of a
[configured provider](#configured-providers).

## Managed services

A `[services.<slug>]` table that holds a field of the card makes that service
managed. `druks.toml` and the secret files own its card. The Connections page cannot change or disconnect it.
The table is for a platform that writes `druks.toml` itself. The installer
renders nothing from it and writes it back as it is. The table holds the plain
fields of the card. Each secret field of the card is a file in
`DRUKS_SECRETS_DIR`:

```toml
[services.waha]
url = "http://control.example/_instance/<uuid>/waha"
```

Here the key is the file `services.waha.api_key`. Druks logs and skips a table
for a service that Druks does not have and that no installed app declares. Druks does not start when a table
holds an invalid field. For a managed service, an admin selects **Connect**
to finish any approval at the provider. The service has no **Change** link.

Druks reads the tables at startup. Restart Druks after a change. A change to a
plain field ends every sign-in of the service, and people sign in again. A new
secret file keeps them. When you remove a table, the card keeps its
credentials. You can then change it on the Connections page again.

An installation with a configured `[manager]` can let a person sign in at
`/mcp` through the manager's sign-in service:

| Key | Purpose |
| --- | --- |
| `manager.authorization_endpoint` | The URL where the person signs in |
| `manager.token_endpoint` | The URL where Druks exchanges the sign-in code for tokens |
| `manager.identity_endpoint` | The URL where Druks asks for the person's id and name |

Set all three keys or leave all three unset. A partial set stops startup and
names the missing keys. With none, `/mcp` accepts only personal access tokens.
The sign-in client uses `manager.audience` as its client id and the secret
`manager.token` as its client secret. The token exchange sends the secret in
the form body and uses PKCE.

Druks uses `https://<urls.webhook_host>` as the public address. Without a webhook
host, it uses `urls.endpoint`. Register
`https://<installation>/mcp/auth/callback` at the sign-in service.
The two discovery documents are
`/.well-known/oauth-protected-resource/mcp` and
`/.well-known/oauth-authorization-server/mcp`.

The token answer of the sign-in service must include `expires_in`. Druks
refuses a sign-in without it. The person's access to `/mcp` ends when that
token expires. Then the person signs in again.

Druks asks the identity endpoint once per sign-in. It sends a POST with
`Authorization: Bearer <manager token>` and the form field `token=<person's token>`.
Only `200 {"id": "...", "name": "..."}` permits the sign-in.
Druks keeps these facts and the OAuth state in the installation's Redis.
Requests use that state without a call to the sign-in service.

The shipped Compose file gives Redis append-only persistence.
Keep its data and the same `secrets_key` across restarts. Druks derives the
token signing key and the encryption key of the sign-in state from that secret.
A change to this secret requires a new MCP sign-in. See
[Connect your agent](connect-your-agent.md).

## Services of Druks

[Services](services.md) lists each service that Druks ships. Druks loads a service
when an enabled app or a [manifest file](manifest-files.md) uses it, or when you
enable it in `druks.toml`. GitHub, Slack, Microsoft Teams, and Twilio are in every
installation. Linear and Jira come with `software_factory`.

When `druks setup` creates `druks.toml`, it enables each service that ships a
[watcher](manifest-files.md#a-watcher-file). Setup leaves the service tables of
an existing file as they are.

To add a service that no enabled app and no manifest file uses, turn it on:

```toml
[services.stripe]
enabled = true
```

A table that holds only `enabled` does not make the service managed. You connect
the service on the Connections page. A service that is not in the installation has
no card and no line in `druks doctor`, and Druks does not import its package.

A service that needs a library that Druks does not install has an extra with the
same name as its slug, such as `druks[cloudflare]`. Install the extra when you turn
the service on. An app that uses the service requires the extra itself.

## Disabled apps and services

One Druks image serves installations with different purposes. A platform that
writes `druks.toml` itself switches an app or a service off for one
installation. The installer renders nothing from these tables. It writes them
back as they are, as it does with `[services.<slug>]`. `druks setup` then renders
`.env` from a file that holds them.

```toml
[apps.software_factory]
enabled = false

[services.jira]
enabled = false
```

`enabled` defaults to true. A disabled app or service does not exist in this
installation. Druks does not load a disabled app. Its pages, its settings, and
the services that it declares are absent. A disabled service is absent from the
Connections page and from `druks doctor`. Start Druks again after a change of
`enabled`.

`[apps.<name>]` also names the app of an App file in
`<DRUKS_DATA_DIR>/manifests/`. Druks makes no app for a disabled App file. It
still checks the file, and the file keeps its name. See
[Install an App file](manifest-files.md#install-an-app-file).

An app that uses a disabled service fails as it fails when nobody connected the
service. Nothing changes stored data. The card and the sign-ins of a disabled
service stay in the vault. The runs of a disabled app stay as they are.

Druks does not start when:

- `[apps.<name>]` names an app that no installed package and no App file
  provides.
- `[apps.<name>]` holds a key other than `enabled`.
- `enabled` is not a boolean, in either table.
- `[services.<slug>]` sets `enabled = false` and holds a card field.
- The check refuses a YAML manifest file in `<DRUKS_DATA_DIR>/manifests/`. A
  refused [Agent file](manifest-files.md#an-agent-file) does not stop the start.

Generate migrations with every app enabled. With an app disabled,
`makemigrations` proposes to drop its tables.

## Personal and installation settings

One Druks installation serves one organization. Separate organizations use
separate installations. **Settings → Instructions** owns the shared harness,
model, billing, effort, fast mode, and timeout defaults. Every account uses
these defaults. Shared instruction overrides take priority. A declared
instruction timeout also takes priority over the installation default. The one
exception is what a person chooses for their own chats with Chat: see
[Choose the model of your chats](chat.md#choose-the-model-of-your-chats).

Effort is one of `low`, `medium`, `high`, `xhigh`, and `max`. A workflow call on
Claude or Pi takes the level as it is. A workflow call on Codex runs `max` as
`xhigh`, where Codex's scale ends. A chat, and a workflow call on OpenCode, run at
the highest level that the model lists, at or below the configured one. When the
model lists no such level, Druks sets none. The harness then picks the effort. A
live chat keeps the effort that it has. Druks does not say when it runs a lower
level.

A saved agent can have an effort of its own: see
[Talk to an agent](chat.md#talk-to-an-agent). An agent with none uses the default
effort, also after an admin changes it. The effort of an instruction override
does not apply to an agent.

**Include apps** is off by default. When it is on, a run loads the apps of the
subscription that it runs on in its sandbox: claude.ai connectors or ChatGPT apps.
An instruction that takes no MCP server loads none.
For an agent, see [Talk to an agent](chat.md#talk-to-an-agent).
See [Harnesses](#harnesses) for what the switch changes in a sandbox.

**Settings → Preferences** edits, on your `Account`, the timezone, the theme, where
your notifications go, and the model of your own chats with Chat. Druks copies the
installation timezone when it creates an account. Later installation changes do not
change existing account preferences. Each page saves its own draft. The choice
[Notifications](#notifications) shows only where Slack is connected. **Screen**
keeps the screen on while Druks shows. It applies at once, and the browser
keeps it, not your account.

Set the installation timezone at the top level of `druks.toml`, before the first table:

```toml
timezone = "Europe/Madrid"
```

Use an IANA timezone. The default is `UTC`. Restart Druks after a change to
apply it. A schedule that a person asked for keeps that person's timezone.

The first account becomes the default account, including in header and JWT modes.
Unattended calls use its subscriptions. The default account has no extra
permissions.

Calls with an explicit account use that account's subscriptions. Missing
subscriptions fail the call. API keys belong to the installation.

The unattended account must be able to use each app that runs on a schedule.
If it is a member, an admin adds it to a team that lists each scheduled app.

The first account is also an admin. Each later person joins as a member when
Druks first resolves their identity. An admin changes a person's role in
**Settings → People**. Only an admin can change shared settings, app settings,
installation connections, provider keys, MCP servers, and notification
destinations. Each person owns their
[browser profiles](#browser-profiles). A member can change personal preferences,
subscriptions, API tokens, and per-person connections and keys. A member can
also pair a phone with a private Bot's number in **Settings → Phones**.

The installation timezone controls the schedules that workflows declare and the
operational day boundaries. It also controls local time in the chats of a
number's bot and bot admin accounts. Your personal timezone controls timestamp
display and local time in your chats. That local time covers the time that an
agent reads, your reminders, and the schedules that you ask an agent for. Gate
notifications use the
run account's preferences. Unattended runs record the default account.
Druks refuses to start a run before account setup.

**Schedules**, in the column of Studio, lists each thing that runs at a set time, by the
day of its next run: the workflows that declare a schedule, your schedules with
agents, and your reminders. Open one to change its time and its days, pause or
resume it, run it now, or delete it. An admin changes the schedule of a workflow,
and App settings show the same fields. A failed save keeps your edits.

The schedule of a workflow uses the installation timezone. Account timezone
preferences do not change its timing. Your schedules and reminders use your
timezone. The window of each one names its timezone. The workflow editor and the
page of a workflow name the installation timezone with the time of a schedule, such
as `Every day at 11:45 (UTC)`.

**Next run** estimates the next invocation from the saved cadence. It does not
confirm scheduler health. For the schedule of a workflow, **Last run** shows the
newest recorded schedule invocation from DBOS, including a dispatch tick. It does
not show the downstream work that dispatch starts. For the schedule of an agent, it
shows the newest result of its items, and **Failed** when the last run of an item
failed.

**Run now** queues one invocation through DBOS without a change to the cadence or
pause state. The window then links to the run. A workflow with `dispatch()` starts
its runs itself, so the window links to none. **Run now** stays off for five
seconds, so that a second click does not queue a second invocation. A paused
schedule stays paused. The invocation uses the same entry and default account as
its scheduled ticks.

The API exposes installation settings at `GET/PATCH /api/settings` and your
preferences at `GET/PATCH /api/settings/personal`. The personal route uses the
authenticated account. It returns `timezone`, `theme`, `notificationChannelId`,
`chatSubscription`, and `dockApps`.

`dockApps` lists the apps that you pinned to your dock, in order. Until you
change the dock, `GET` returns `null` and the dock has no app. The dock shows
the first five apps of the list that you can use. To change the dock, send the
full list of app names in a `PATCH`. List each name only once. An empty list
removes all app tiles. If you omit `dockApps` or send `null`, the dock stays
as it is. The API stores the names you send.

`chatSubscription` is the provider of the subscription that runs your
own chats with Chat: `anthropic`, `openai`, or `null`, which follows Chat's row. A
`PATCH` without `chatSubscription` leaves it as it is, and `null` clears it. The route
rejects a subscription that you have not connected. See
[Choose the model of your chats](chat.md#choose-the-model-of-your-chats). The route
rejects execution settings. The installation API rejects timezone changes.

## Core process settings

| Variable | Default | Purpose |
| --- | --- | --- |
| `DRUKS_DATABASE_URL` | local `druks` Postgres | Runtime and DBOS database. A [secret](#secrets) |
| `DRUKS_APPS_DATABASE_URL` | `druks_apps` on the server of `DRUKS_DATABASE_URL` | The [database for the app server](deployment.md#databases-and-access-to-postgres). It must be on the same server. Its login has the name of the database with `_server` at the end. The Postgres of Compose admits only the default. A [secret](#secrets) |
| `DRUKS_APP_SERVER_IMAGE` | empty | The Druks image that [the app server](deployment.md#the-app-server) runs. With a value, the apps that do not ship with Druks run in the app server, and `druks apps install` changes them with no restart. Without one, `web` runs them. The installer sets it when you run it with `DRUKS_APP_SERVER=1` |
| `DRUKS_APPS_DATABASE_HOST` | set by the installer with an app server | The second address where the Postgres of Compose listens. Without a value, it listens only on `127.0.0.1`. Druks gives this address to the app server when the host of `DRUKS_APPS_DATABASE_URL` is `localhost`, `127.0.0.1`, or `::1` |
| `DRUKS_DATABASE_POOL_SIZE` | `20` | Connections each process keeps open for requests and workflow steps |
| `DRUKS_DATABASE_MAX_OVERFLOW` | `30` | Extra connections each process opens under load and closes after use |
| `DRUKS_DBOS_POOL_SIZE` | `20` | Connections each process keeps for DBOS |
| `DRUKS_TEST_DATABASE_URL` | local `druks_test` Postgres | What the shipped pytest fixtures use, never the runtime's |
| `DRUKS_TEST_REDIS_URL` | `redis://127.0.0.1:6379/15` | What the shipped pytest fixtures flush |
| `DRUKS_REDIS_URL` | `redis://127.0.0.1:6379/0` | Coordination, caches, and MCP sign-in state. A [secret](#secrets) |
| `DRUKS_DATA_DIR` | `/var/lib/druks` | Logs, artifacts, Druks files, installed skills |
| `DRUKS_HARNESS_CONFIG_ROOT` | `~/.config/druks/harnesses` | Optional harness configuration copied into sandboxes |
| `DRUKS_LOG_LEVEL` | `INFO` | Python and DBOS log level |

`log_format` sets the format of the log. It has no environment variable. Set it
as a top-level key of `druks.toml`, before the first table:

```toml
log_format = "json"
```

With the default `text`, each record is one line of text:
`<time> <level> <logger> <message>`. A traceback continues on the next lines. DBOS, FastMCP, and uvicorn write in their own text formats.

With `json`, each record is one JSON object on one line, with `time` in UTC,
`level`, `logger`, `message`, and `exception`. `exception` holds the traceback,
or `null` when the record has none. Inside a span that Druks sends, a record also
holds `trace_id` and `span_id` in hex. The records of DBOS, FastMCP,
and uvicorn, and the migration lines of `druks init-db`, take the same form, on
standard error. Restart Druks after a change.

Each Druks process can open up to `DRUKS_DATABASE_POOL_SIZE` +
`DRUKS_DATABASE_MAX_OVERFLOW` + `DRUKS_DBOS_POOL_SIZE` + 1 Postgres connections.
The extra connection is the DBOS notification listener. With the defaults, this
is 71 of the 100 connections that Postgres allows by default.

Postgres stores durable state. Redis does not store workflow state. It supports
short-lived concerns including webhook delivery claims, OAuth state and token
caches, and the sandbox provisioning gate.

## Traces

Druks sends traces over OTLP when you name an endpoint. Without an endpoint,
Druks records no span and sends nothing.

```toml
[traces]
endpoint = "https://collector.example.com/v1/traces"
```

`traces.endpoint` is the full URL of the traces endpoint of your collector,
with its path. Every collector that takes OTLP works. Only this key enables traces.
The `OTEL_EXPORTER_OTLP_ENDPOINT` variable of OpenTelemetry does not. The
headers that the collector requires, such as an API key, are the secret
`traces.headers`. Set `DRUKS_TRACES_HEADERS` in the
[secrets](#secrets-of-an-installation) section of `.env`, as `name=value` pairs
separated by commas:

```text
DRUKS_TRACES_HEADERS=x-api-key=<key>,x-team=<team>
```

Druks sends protobuf over HTTP, never JSON. It ignores
`OTEL_EXPORTER_OTLP_PROTOCOL` and `OTEL_EXPORTER_OTLP_TRACES_PROTOCOL`. It sends
the spans in batches. It sends the last batch when the process stops.

A trace shows:

- A span for each execution of a run, named after the workflow. It carries
  `druks.app` and `druks.run_id`. A run about a subject also carries
  `druks.subject_type` and `druks.subject_id`.
- A span for each durable step of the run, under the span of the run. DBOS
  makes these spans.
- A `gate_wait <gate>` span for each wait at a gate, from the park to the
  answer. It carries `druks.gate` and `druks.run_id`. A wait that a timeout or a
  cancel ends shows as an error. A person spends the time at a gate. The working
  time of a run is its span minus its gate waits.
- An `agent_call <agent>` span for each agent call, also for a call inside a
  `@step`. It carries `druks.agent`, `druks.run_id`, `druks.harness`, and
  `druks.model`. When the harness reports usage, the span also carries the
  token counts as `druks.usage.*` and the cost in US dollars as
  `druks.cost_usd`.
- A span for each request to Druks, each database statement, and each call
  that Druks makes through httpx. The work in a sandbox has no spans. The span
  of the step that waits for it covers it. The span of a request to Druks
  carries the sizes of its bodies in bytes, as `http.request.body.size` and
  `http.response.body.size`. The sizes come from `Content-Length`, so a stream
  has no response size. The span also carries the ID of the account that made the
  request, as `druks.account_id`. A webhook has no account.

Each span names its service, `druks`, as `service.name`. It also names the host
of the webhook URL as `druks.host`. A collector can then tell one installation
from another. Druks keeps the trace of every run. A
[recovered run](concepts.md#durability-and-recovery) shows in a second trace.

Three kinds of repeated work send no span, so that they do not hide the
traces of the runs:

- The health check, `GET /health`.
- A read that the dashboard repeats. The dashboard sends the first read of a
  URL as usual. It marks each later read of the same URL with a `traceparent`
  header whose sampled flag is off. Druks drops the statements and calls of that
  request. It sends the span of the request only if the request returns a 5xx
  status or takes longer than 1 second.
- The database polls of an open stream. The request that opens the stream
  sends one span.

The span of a repeated read that failed or was slow carries
`druks.repeated_read`. Druks sends only the slow and failed repeated reads, so
they make a route look slower than it is. Exclude spans with
`druks.repeated_read` when you calculate averages, percentiles, or error rates.

Every caller can mark its own request this way. Druks then treats that request
as a repeated read. A run always keeps its trace.

With [`log_format = "json"`](#core-process-settings), inside a span that Druks
sends, a log record carries the `trace_id` of the span's trace. A JSON line then
opens its trace in the collector. The log records of a repeated read carry no
`trace_id`: Druks knows only at the end of the request whether its span leaves.

A span leaves the process with only its identifiers, its route template, and the
attributes that this section names. Druks removes the rest before the export:

- A request shows its method, its route template, its status code, the sizes of
  its bodies, and the ID of its account. Its path, its query, and the username of
  the account do not leave.
- A call through httpx shows its method, the host that it reached, and its
  status code. Its URL does not leave, with its path, its query, and its user.
- A statement shows its SQL without the values of its parameters.
- No header and no request or response body leaves.
- An exception shows its type only. Its message and its traceback do not
  leave, because they can quote a request, a response, or the output of an
  agent. A failed run also shows its failure code as `druks.failure_code`,
  for example `timeout` or `rate_limited`. Find the message on the failed run
  in the dashboard, by the `druks.run_id` of the span.

A call through httpx sends only `traceparent`, never the `tracestate` or the
`baggage` of a caller.

## Public URLs and access control

| TOML key | Purpose |
| --- | --- |
| `urls.endpoint` | Browser-visible dashboard URL and MCP OAuth callback base. It is also the `/mcp` base when `urls.mcp_url` and `urls.webhook_host` are empty. WebSocket upgrades must come from its host. When it is empty, they must come from the request's `Host` |
| `urls.webhook_host` | Public webhook hostname and the HTTPS host for this installation's `/mcp` endpoint. Druks uses `/mcp` there when `urls.mcp_url` is empty |
| `urls.mcp_url` | The URL of this installation's `/mcp` endpoint. A box and the calls server dial it, for the Druks tools and the agent browser. When it is empty, the default, they use `/mcp` on the webhook address: `urls.webhook_host`, else `urls.endpoint`. A box that sends through the secrets proxy then uses `https://druks.internal/mcp`. Druks does not start when it is set and is not an absolute `http` or `https` URL |
| `identity.mode` | `none` (default, no authentication, single operator), `header` (edge-asserted identity), or `jwt` (validated edge-signed assertion) |
| `identity.header` | The trusted identity header. The shipped Caddy edge also uses it. Header and JWT modes have no default and require it |
| `identity.jwks_url` | `jwt` mode: where the edge publishes its signing keys |
| `identity.jwt_issuer` | `jwt` mode: required `iss` claim value |
| `identity.jwt_audience` | `jwt` mode: required `aud` claim value |
| `identity.jwt_identity_claim` | `jwt` mode: the JSON Pointer to the account identity in the verified payload (default `/email`) |

The `urls.webhook_host` listener binds every interface. A second TLS
terminator on the same box, for example `tailscale serve` on the tailnet
address, collides with it on port 443. One of the two stops. To keep the
other addresses free, set `DRUKS_WEBHOOK_BIND_HOST` in `[env]` to the public
address. Caddy then serves only that address. To keep IPv6, list the IPv4
and the IPv6 addresses.

`urls.endpoint` and `urls.webhook_host` are different. The first is where an
operator's browser reaches Druks. The second is the public ingress host for
webhook senders. They can share a hostname on exe.dev.

Set `urls.mcp_url` when a box reaches Druks's `/mcp` at an address that the
providers do not reach, such as a private network. Slack, GitHub, Twilio, and
WhatsApp keep the webhook address. The key that a box holds for `/mcp` goes only
to the host of `urls.mcp_url`. The [calls
server](deployment.md#the-calls-server) must also reach this address.

A box sends its `/mcp` requests through the secrets proxy. The proxy swaps the
box's key on HTTPS only, so the address must be `https`. An address on a
private network also needs `SECRETS_PROXY_PRIVATE_NETWORKS` on `drukbox-proxy`.

When `urls.mcp_url` is empty, a box that sends through the secrets proxy
reaches `/mcp` at `https://druks.internal/mcp`. No DNS answers that name. The
proxy answers it, swaps the key, and forwards only `/mcp` to the web port on the
host loopback. `deploy/compose.yaml` sets this route. The calls server does not
send through the proxy. It keeps the webhook address.

The listener at this address must serve only `/mcp`, like the webhook listener.
It must not be the `:8000` dashboard listener or the web port. A box that reaches
either one can send the identity header and act as an operator.

Druks does not authenticate browsers. The dashboard and internal API resolve
operator identity per request, in this order:

1. **Personal access token.** If an `Authorization` header is present, it must
   authenticate. A malformed or inactive bearer returns a 401. Druks does not
   continue to another mode.
2. **Header mode (`header`).** The edge authenticates the operator. The edge can
   be exe.dev, Teleport, or Cloudflare Access. It supplies exactly one nonblank
   `identity.header` value. Druks removes outer whitespace and maps the value to
   an account. Druks creates the account at first access.

   The edge controls who can access Druks. Account values are case-insensitive.
3. **JWT mode (`jwt`).** This mode uses the assertion channel from `header`
   mode. Its value is a signed JWT. Druks validates the RS256 signature
   against `identity.jwks_url`. It caches keys for one hour. A token signed with
   an unknown key ID makes Druks fetch the keys again at once.

   The `exp`, `iss`, and `aud` claims must match the configuration. Druks
   resolves `identity.jwt_identity_claim` in the verified payload and maps the
   selected value to an account. A validation error returns a 401 without token
   material. Druks uses a fixed RS256 configuration and does not negotiate it.
4. **No-authentication mode (`none`).** This mode has no authentication or
   identity edge. Druks resolves the only account. In an installation with no
   account, the first visit creates the operator account with the username
   `operator`. A provider connection does not create or rename an account.

   More than one account is configuration drift. Druks refuses requests and
   startup in this state.

When Druks resolves an operator for the first time, it creates their account and
starts its [Set up Druks](chat.md#set-up-druks) conversation in one transaction.
An account that already exists and a bot's account get none.

In JWT mode, `identity.jwt_identity_claim` uses
[JSON Pointer (RFC 6901)](https://www.rfc-editor.org/rfc/rfc6901.html).
Set it in the deployment's `druks.toml`:

```toml
[identity]
jwt_identity_claim = "/traits/email"
```

`/email` selects a top-level claim. `/traits/email` selects a nested claim.
`/people/0/email` selects a claim from the first object in an array.

Dots are literal key characters. Within a key, encode `/` as `~1` and `~` as
`~0`. For example, `/https:~1~1id.example~1email` selects the key
`https://id.example/email`.

Druks refuses invalid pointer syntax at startup in JWT mode. Druks does not
accept bare claim names or dot paths.

The selected value must be a nonblank string. Druks removes its outer
whitespace. A missing path, invalid traversal, or another result shape
returns a 401. Druks then creates no account. The extraction has no
provider-specific behavior.

A subscription is always one person's. An API key is the installation's:
one per provider, owned by no account. Every account sees it in
**Settings → Providers** with the name of the person who last pasted it. A
paste from an admin replaces it. Disconnect clears the secret and retains
the credential identity for historical agent-call billing references. The key
of a [configured provider](#configured-providers) comes from a file, and shows
no person.

Before you enable `jwt` mode, make sure that the edge uses the configured header,
claims, and rotation process.

The edge in `header` mode must authenticate each dashboard request. It must
remove client-supplied copies of the configured identity header. Then it must
put the authenticated value in the header. Otherwise, a client can select an
identity. The edge must also terminate TLS and set HSTS.

`jwt` mode has the same header-removal requirement. It also adds cryptographic
provenance. A forged value fails signature validation and returns a 401. Thus,
a bad proxy configuration does not create an impersonated identity.

The shipped Caddy listener is loopback HTTP behind that edge. The Druks web
listener itself binds loopback by default. In `none` mode there is no
authentication. Keep the listener on loopback. Never publish it.

A public listener that bypasses the identity edge must not forward the
configured identity header. The shipped webhook listener serves only
provider-authenticated `/_external/*`, signed file links at
`GET /_external/files/*`, agents' pictures at `GET /media/*`, and
token-authenticated `/mcp` routes and their
[sign-in documents](#managed-services). The
issuer listener serves only the `/api/secrets/*` route, which authenticates the
sandbox's identity bearer. These routes do not resolve the header. A future
public listener must keep the same isolation.

Public `GET` and `POST /_external/*` routes bypass the identity gate and use
their own authentication. Webhooks use signature validation. A webhook answers a
`GET` only to the check of its address that its provider sends. The notification response
route uses its correlation token. `GET /_external/files/<file-id>` serves a
file only to a [link that Druks signed](files.md#give-a-provider-a-link-to-a-file),
until the link ends. `GET /media/<file-id>` serves
a file only while it is an agent's picture.

## Personal access tokens

Agents and other non-browser clients use personal access tokens for the
internal API. Mint these tokens in Settings → API tokens. Send a token as
`Authorization: Bearer <token>`. A token has the form
`druks_pat_<prefix>_<secret>`. Druks stores only the SHA-256 hash of the full
token. It shows the plaintext one time and expires the token after 365 days.

If the header is present, it must authenticate. A bad token returns a 401.
Druks does not use edge identity as a fallback. Token management accepts only a
signed-in identity. It refuses requests that contain an `Authorization` header.
Thus, a leaked token cannot mint or revoke tokens.

If someone compromises a token, mint a replacement. Then revoke the old token in
Settings → API tokens. Revocation is immediate. The list shows the prefix and last
use of each token.

Druks updates last use each hour. Agents consume the API through the MCP
endpoint. See [Connect your agent](connect-your-agent.md).

## GitHub

Druks acts at GitHub as one **operator GitHub App**. This app is its service
identity. The GitHub App receives webhooks and does domain writes such as branches,
pull requests, comments, labels, and merges. Its credentials live encrypted
in Postgres.

Until an operator connects GitHub, agent runs stop with a direct message.
`druks doctor` reports that no GitHub connection exists.

In **Settings → Connections**, select **Connect** for GitHub, then **Create it
at GitHub**. Enter an organization or leave the field empty for a personal
account. Accept the request. Druks stores the credentials and opens GitHub.
Choose the repositories that Druks can use.

Before you create the app, set `urls.endpoint` to the dashboard base URL. If
you set `urls.webhook_host`, the webhook uses that host. Otherwise, it uses the
endpoint host. GitHub refuses a webhook on a local address. Thus, when the
webhook address is not HTTPS, as on a [local install](full-local.md), Druks
creates the App with no webhook and no event subscriptions. GitHub events then do
not reach Druks. Work starts in the dashboard.

To paste credentials, select **I already have an app**.
Enter the GitHub App ID, client ID, client secret, original PEM private key, and
the webhook secret if the App has a webhook. Druks validates the App ID and the
key against GitHub and stores the app slug. Each operator client then uses this
service-identity row. Webhook deliveries use its stored secret for validation.
Leave a secret blank to keep it. A new client ID needs a new secret.

The App's slug is the handle that people tag in an issue or pull request comment,
for example `@druks-acme`. A person signs in to Druks through the same App. Their
sign-in links their GitHub account to their Druks account. See
[Chat](chat.md#github). The client ID and secret are the App's OAuth client.
A new paste with the same client ID keeps every linked account. A paste with
another client ID revokes them.

To register the GitHub App manually, use this webhook URL:

Webhook URL:
`https://<webhook-host>/_external/github/events/`

Callback URL:
`<endpoint>/api/oauth/callback`

Subscribe to check run, check suite, issue comment, issues, pull request, pull
request review, pull request review comment, push, repository, status, and
workflow run events. Keep **Expire user authorization tokens** on. Druks
refreshes a person's sign-in with the refresh token that comes with it. Druks
refuses a sign-in that has no refresh token.

| Repository permission | Access |
| --- | --- |
| Metadata | Read |
| Contents | Read and write |
| Pull requests | Read and write |
| Issues | Read and write |
| Checks | Read and write |
| Commit statuses | Read and write |
| Workflows | Read and write |
| Actions | Read and write |
| Repository creation | Write |
| Administration | Read |
| Discussions | Read |
| Dependabot alerts | Read |
| Code scanning alerts | Read |

| Organization permission | Access |
| --- | --- |
| Members | Read |

| Account permission | Access |
| --- | --- |
| Email addresses | Read |

Install the GitHub App on the repositories that Druks will use. This
installation set defines where `software_factory` can act. Personal access
tokens are not a supported substitute.

To change a permission on an existing App, open the App on GitHub under
**Developer settings → GitHub Apps → Permissions & events**. Set the permission
and save. Each account that installed the App then accepts the change.
`druks doctor` names each permission in these tables that the App lacks.

A sandbox never holds an installation token. It holds a placeholder in
`GH_TOKEN`. Git and `gh` read it through Drukbox's setup. The Drukbox
secrets proxy swaps the placeholder for a token that Druks mints for the
sandbox's repo, with the expiry that GitHub gives it. The proxy fetches a new
token before that token expires. The token reaches that repo and the project's
other repos that the same installation covers, and no other repo.

The `software_factory` build clones and pushes as the operator App. A review
clones as the reviewer App when one is connected. Builds and reviews also get the
GitHub MCP server for `api.githubcopilot.com`. The build's server acts as the
operator App. The review's acts as the review identity.

On each active host, the GitHub card holds the credentials of the operator
GitHub App. Open **Settings → Connections**. Connect GitHub with the
App ID, client ID, client secret, private key, and webhook secret of that App.
Do not create a replacement GitHub App. Its webhook and installations use the
pasted credentials.

If the client ID is missing, open GitHub and select **Change**. Enter the
client ID and a new client secret from the App settings. Select **Save**.
Then add the callback URL to the App on GitHub.

### Repository configuration

A repository configures the `software_factory` build in
`.druks/software_factory/config.yml`. `on_approval` sets what Druks does when a
reviewer approves the pull request:

| Value | Behavior |
| --- | --- |
| `none` | Default. Druks marks the pull request ready for review and ends the build. The repository's own process merges it. Druks records the merge when GitHub announces it. |
| `merge` | Druks squash-merges the pull request, or arms auto-merge when checks still run. |

When GitHub refuses both the merge and auto-merge of a pull request that is
behind its base, Druks updates the branch each time it asks GitHub to merge.
When the head moves within a minute, Druks waits for CI on it and asks GitHub
to merge again. If GitHub refuses and that CI is red, the work goes back to the
implementer. A merge that GitHub still refuses parks the build with the
reason, such as a branch behind its base, a conflict, or a draft. It parks
even when `gates.implementation_approval` is `none`. That park asks the
assignee for a review, unless a person approved this head and no new commits
came after that approval. Fix the cause on GitHub, then approve the pull
request or merge it by hand. After an approval, the build ends when GitHub
accepts the merge. After a merge by hand, it ends when GitHub announces the
merge.

After each round of the implementer, the build waits for CI on the head before
the review. Red CI on a new head returns the work to the implementer, which can
rerun a failed job that its change did not cause. When the implementer pushes
nothing, the build reads CI on that head again and then starts the review. The
pull request leaves draft when the review of a head with green CI requests no
changes, or when a person approves it. When the rounds end and the pull request
is still a draft, the build waits for a person, even when
`gates.implementation_approval` is `none`.

Each agent of a build keeps its conversation for the build. Red CI, a review that
requests changes, and a person's request reach the implementer as the next
message of that conversation. The implementer then does not read the code and
its own change again. This needs Claude Code as the agent's CLI. With another
CLI, each round starts a new conversation.

When Druks receives a push to the default branch that changes `config.yml`, the
next build uses the new file. When a team lists Software Factory, this happens
only for a push by a person who can use Software Factory. Druks refuses a push by
every other author, a merge by the operator App included. The next build then
keeps the old file.

`rig` describes the rig of the repository. The rig is a second, bigger computer.
The build agent runs the heavy commands of the repository on it, such as the test
suite. The agent's own sandbox has the same size for every repository.

```yaml
rig:
  setup: .druks/software_factory/setup.sh
  start: .druks/software_factory/start.sh
  env:
    DATABASE_URL: postgres://localhost/test
  machine: big
```

| Key | Meaning |
| --- | --- |
| `setup` | Required. A script that installs what the repository's commands need, such as a database server or a toolchain. Druks builds an image from it. |
| `start` | A script that the build agent runs on the rig before the commands. It starts the services that the commands need to find running. It also syncs the dependencies. The agent runs it each time that it asks for the rig. Make the script safe to run more than once. |
| `env` | Variables that Druks sets when the rig boots. Druks reads them from the repository. Do not put a secret here. |
| `machine` | The name of the [machine](#machines) that the rig runs on, such as `big`. `druks.toml` declares it. Without it, the rig runs on the default machine. |

Druks creates the rig when the build agent asks for it. A run has one rig at
most. The rig holds no credentials. The agent copies its work to the rig and
runs commands there over a private tunnel between the two machines. Druks removes
the rig when the run waits for an approval, and when the run ends.

Both scripts are files in `.druks/software_factory/`. Druks reads `setup` from
the default branch. A pull request cannot change the image of the rig that its
own build uses. The agent runs `start` from its own work, as it runs the tests.
Druks builds the image when it profiles the repository. It builds the image
again after a push to the default branch that changes a file in that folder. The
run shows **Building sandbox** while the image builds. The profile fails when the
default branch lacks the `setup` script, when `druks.toml` does not declare the
rig's `machine`, or when the image does not build. The repository then keeps its
last profile.

The same folder holds `review.md`, the repository's rules for the implementer
and the reviewer. The build and review prompts read it when the checkout has
one. It is the last word where it and a prompt disagree. A section heading
that is a path glob, for example `## frontend/**`, marks the rules for that part
of the repository.

### Review identity (optional)

The bundled `software_factory` app declares an optional service, **GitHub
Reviewer**. GitHub does not let an App approve a pull request that it authored.
Without a reviewer App, reviews publish as comments from the operator App.
Connect a second App to let reviews approve pull requests and request changes.

In **Settings → Connections**, select **Connect** for GitHub Reviewer, then
**Create it at GitHub Reviewer**. The flow is the same as for the operator App. Install the
reviewer App on every repository that has the operator App. A build hands its
pull request to a review that runs as the reviewer App. When that review fails,
the build fails with the review's reason.

To register the reviewer App manually:

1. In GitHub, open your account or organization settings. Select
   **Developer settings → GitHub Apps → New GitHub App**.
2. Enter a unique App name and your Druks homepage URL. Leave the callback URL
   empty and clear **Active** under **Webhook**. The reviewer receives no
   webhooks and signs in nobody.
3. Set these repository permissions: **Metadata: Read-only**,
   **Contents: Read-only**, and **Pull requests: Read and write**.
4. Create the App. On its settings page, record the **App ID** and select
   **Generate a private key**. Keep the downloaded PEM file.
5. Select **Install App**. Install it on every repository that has the operator
   App.
6. For **GitHub Reviewer**, select **I already have an app**. Paste the
   App ID and the full PEM private key. Druks encrypts the private key before
   storage.

See GitHub's [App registration guide](https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/registering-a-github-app)
for account and organization registration details.

## Ticketing integrations

Select the tracker in **Software Factory → Settings**. The default is Linear.
**none** leaves Software Factory without a ticket tracker. In Set up Druks, the agent
asks where your tickets are when the first task is a build, and an admin saves the
tracker on the [tools card](chat.md#connect-your-tools). That save changes only the
tracker. The status settings keep their values.

**Linear** and **Jira** are service identities. Connect them from **Settings →
Connections**. For Linear, select **Use an API key instead** to enter a key and webhook
secret. The Jira identity uses a base URL, email, API key, and webhook secret.
For an Atlassian service account, the email is its address at
`serviceaccount.atlassian.com`.

Druks validates the credentials before it stores them. Linear, Jira, and GitHub
share five status settings: trigger, in progress, in review, done, and resting.
When the selected tracker is connected and lists its statuses, the settings page
offers them as choices. After you change the tracker, save the settings to list
the statuses of the new tracker.

An empty in review or resting status leaves the ticket where it is. An operator
cancel moves the ticket to the resting status only if the ticket is in progress
or in review. A pull request that closes without a merge does the same. The
settings refuse a resting status equal to the trigger status, because that move
starts a new build.

Select **druks** to use the ticket board on this appliance. That choice needs no
credentials. The status settings stay hidden. The trigger status is
Ready for Agent. The done status is Done. Neither is a setting.

Select **GitHub** to take work from GitHub Issues in the repositories that the
operator GitHub App is installed on. That choice needs no second
credential. See [GitHub Issues as the tracker](#github-issues-as-the-tracker).

The dashboard shows the board and the ticket pages only for **druks**. Each
ticket selects a GitHub repository from a Software Factory project. Druks derives
each project's ticket prefix from the project name. It takes the first two
letters and one later letter. It uses the first prefix that no other project
holds. An identifier is `{prefix}-{n}`. Druks mints it once. A move to another
repository keeps it.

A ticket that enters Ready for Agent opens a build against the selected
repository. If a scheduled, running, or parked run already exists for that
ticket, Software Factory does not start another.

An agent's `start` tool does not move the ticket to the trigger status. The
build moves the ticket to the in-progress status when it runs.

A build opens its pull request in one repository. A ticket that enters the
trigger status names that repository with a label or with its project. The name
is the name of a repository in a Software Factory project, with or without its
owner. A ticket that names no such repository opens no build. Druks posts the
reason as a comment on the Linear, Jira, or GitHub ticket. An agent's `start`
tool takes the repository as `owner/name`. A ticket keeps the repository of its
first build, and `start` refuses another one.

The agent tools `start`, `review`, `create_ticket`, and `update_ticket` take any
repository that the operator GitHub App can reach. The first time that a tool
names a repository, Software Factory registers it. The repository joins the
project that has the repository's name, and Software Factory profiles it, as
**Software Factory → Projects** does. If no project has that name, Software
Factory creates one. The tools refuse a repository that the App cannot reach.

An agent reads and answers a board ticket through this appliance's own `/mcp`.
The server lists the five ticket tools only while the tracker is **druks**. A
build whose tracker is **druks** asks for that server. You paste nothing and
connect nothing. Druks mints the token of the account that the run belongs to.
The token allows only the five ticket tools.

A comment that the agent writes then carries that person's name. The token
appears in that person's API tokens. Druks mints another once they retire it.

The server uses this installation's [/mcp
address](#public-urls-and-access-control). The box must reach that address. The
agent reads a ticket with `software_factory_get_ticket` and posts with
`software_factory_add_comment`.

The webhook URLs are `/_external/linear/events/` and `/_external/jira/events/`.
The Jira webhook uses a Jira Automation **Send web request** action.

Select **Issue data (Jira format)** as its body. Druks accepts the REST issue
JSON under `issue`. Put the shared token in the `x-druks-webhook-token` header.
Put `{{initiator.accountId}}` in the `x-jira-initiator` header so that Druks
knows who moved the ticket. See [Jira's user smart
values](https://support.atlassian.com/cloud-automation/docs/jira-smart-values-users/).

Druks refuses a delivery without that header with a 400, which the audit log of
the rule shows. `druks doctor` treats a disconnected tracker identity as
optional when that tracker is not selected. It reports pending setup if the
selected tracker is Linear, Jira, or GitHub and its identity is missing.

Start the rule only when the status of an issue changes. Druks comments on a
ticket that names no repository. A rule that also starts on a comment sends that
ticket again, and Druks comments again, without end.

A ticket at the trigger status opens no build while a ticket that blocks it is
open. On Linear, a blocker is a "blocked by" issue. It is open until its state
is completed or canceled. On GitHub, a blocker is a "blocked by" issue
dependency. It is open until the issue gets the done label or closes.
GitHub lists only the dependencies that the installation of the ticket's repo
can read. A blocker in a private repo outside that installation does not hold
the ticket.

On Jira, a blocker is an issue link of the Blocks type. It is open until its
status category is Done. On the **druks** board, a blocker is a ticket in the
**Blocked by** field. It is open until it is Done.

An open blocker whose pull request is out of draft does not hold the ticket
when two things are true. It is the only open blocker of the ticket. It is the
only blocker of the ticket that has work in the ticket's repository, because a
branch holds the change of one blocker. A blocker in another repository holds
the ticket until it is done.

When a blocker's pull request comes out of draft, or when the blocker moves to
the done status, Druks reads each ticket that it blocks. A ticket at the trigger
status with no other open blocker starts its build. On the board, a ticket at
the trigger status also starts its build when an edit of **Blocked by** leaves
it no open blocker. No person starts that build. It uses the account of the
ticket assignee. A ticket that waits on a blocker and leaves the trigger status
does not build. Druks cancels its work item.

A build that starts on a blocker's open pull request works on the branch of
that pull request and opens its pull request against that branch. If the
blocker has merged by the time the build creates its branch, the build starts
on the default branch.

When the blocker's branch changes, Druks force-pushes the branch of each pull
request that is built on it. That folds the commits of the branch into one and
keeps the last message. When the blocker merges, Druks makes the default branch
the base of each such pull request and moves its branch there in the same way.
A branch that already holds the blocker's merge stays as it is. If a change
cannot apply, that ticket's build stops, and its branch stays as it is. When a
blocker's pull request closes without a merge, the builds on its branch stop. A
change below a pull request starts no second agent review of it: GitHub runs its
checks again.

With `on_approval: merge`, Druks merges an approved pull request only after the
one below it. It waits for the blocker to merge, then for the checks to finish
on the new head, and then asks GitHub to merge. If GitHub refuses and the
checks are red, the work goes back to the implementer. A review that asks for
changes in the meantime goes to triage, as it does at the review gate.

A chain builds each ticket on code that no person has approved yet. Keep
`gates.implementation_approval` at its default, `human`, for a repository that
builds chains, so that a person approves each pull request.

A GitHub workflow that runs only for pull requests on the default branch does
not run for a pull request on a blocker's branch. To get its checks before the
blocker merges, remove the branch filter from the workflow. To keep the filter,
add `agent/**` to it. Druks names each branch `agent/<ticket>`.

On Linear, the planner can split a ticket whose work needs more than one pull
request. It proposes one ticket for each repository, with the "blocked by" links
between them. A person approves the proposal whatever the plan gate. Druks
then creates each ticket as a sub-issue of the split ticket, at the resting
status and with the label of its repository. It also adds the links. The split
ticket opens no pull request and returns to the resting status.

When the same ticket splits again, Druks reuses the tickets that it created for
it and adds the links that are missing. Druks removes no ticket and no link. A
ticket that the new proposal leaves out still blocks the tickets that it blocked,
until you cancel it.

Software Factory starts a Linear, Jira, or GitHub build under the Druks account
of the person who moved the ticket. If that person has no account and no team
lists Software Factory, the build uses the account of the ticket assignee. If
the ticket has no assignee with an account, the build uses the default account.
If a team lists Software Factory, a move by a person with no Druks account opens
no build.

Linear sends that person in its webhook. Its documentation says that it names no
person only for a deleted person or integration. A build with no person uses the
account of the assignee or the default account, in that order. Jira sends that
person in the `x-jira-initiator` header. GitHub sends the person who added the
label.

A label that the operator App adds counts as a person with no Druks account. A
Linear person has the account of their Linear sign-in. A Jira person has an
account when their Jira ID matches the [provider account](#oauth-grant-identity)
of an MCP connection that they made. A person makes such a connection with
**Connect** on a server where each person uses their own account.

A connection for everyone has no account. It does not match. A GitHub person
has the account that their [GitHub sign-in](#github) links. When two accounts
match, neither one counts. A **druks** ticket build uses the account of the
ticket assignee.

When a team lists Software Factory, a move by a person who cannot use it opens no
build. Druks logs the refusal and acknowledges the delivery so that the tracker
does not send it again. The work item records nothing.

### GitHub Issues as the tracker

GitHub has no status field. Thus, the GitHub tracker reads the five status
settings as **label names**. An issue that gets the trigger label opens a build.
The label arrives through the operator App's webhook. Thus, the App must
subscribe to the **issues** event. An App made with **Create it at GitHub** subscribes to
it. Add the event to an App that does not subscribe to it, such as one that you
registered by hand.

The status settings default to Linear status names. Name them for GitHub, for
example `ready-for-agent` and `agent:in-progress`. The settings page lists no
labels. You type them. GitHub creates a missing label with a default color the
first time Druks sets it. The labels act as one status. A label that Druks sets
removes the others, the trigger label too. The done label also closes the issue.

A label from a person opens a build. A label that Druks sets through the agent
`start` route also opens one. A label from another App does nothing. The issue's
repository must be in a Software Factory project. The build opens its pull
request there. A ticket key is `owner/repo#number`, because issue numbers repeat
across repositories. In a URL path, encode its `#` as `%23`.

## WhatsApp

**WhatsApp** is the service identity that Druks reaches WhatsApp through.
[WAHA](https://github.com/devlikeapro/waha) is an open source WhatsApp HTTP API
that you run beside Druks. Connect it from **Settings → Connections**
with WAHA's address and a key.

Druks uses this key only to create and delete a linked number's session and its
session key. When you run WAHA yourself, the key is WAHA's admin key. Every other
call uses the session key of the number. Druks checks neither value when you save
the card. You find a wrong key when you link a number.

For deployment-managed WAHA, use [managed services](#managed-services).

Run WAHA with the NOWEB or GOWS engine. Druks takes each reply's message ID from
WAHA before it sends the reply. Druks refuses a number that links on another
engine. WAHA must reach this webhook URL:

Webhook URL:
`https://<webhook-host>/_external/waha/events/`

Set `urls.webhook_host`, or `urls.endpoint`, before you link a number. Druks
writes the URL, the session's webhook secret, and the chats to ignore (status
updates, channels, and broadcasts) into each session's config. Each event
carries an HMAC SHA-512 signature. Druks refuses an event without a valid one. See [Chat](chat.md#whatsapp) for how to link a number.

## Slack

**Slack** is the service identity that Druks answers Slack messages as: one Slack
app in one workspace. Create the app from Druks's manifest, paste its keys, and
install it from Druks.

1. Set `urls.endpoint`. Set `urls.webhook_host` when Slack must reach Druks at
   another host.
2. In **Settings → Connections**, select **Connect** for Slack, then **Create it
   at Slack**. Slack opens its app creation page, which shows the app of Druks's
   manifest.
3. Select the workspace, review the app, and create it.
4. From **Basic Information**, paste the signing secret, client ID and client
   secret into Druks. Select **Save**.
5. Select **Continue to Slack**. Allow the app in the workspace. Druks keeps
   the bot token, the workspace, and the bot user.
6. In the Slack app's **Event Subscriptions**, verify the Request URL again.
   Slack's first check ran before the card held the signing secret. Druks
   refused that check.

The manifest asks for the bot scopes `chat:write`, `chat:write.customize`,
`channels:history`, `channels:read`, `groups:history`, and `groups:read`. It
also asks for `im:history`, `mpim:history`, `users:read`, `files:read`,
`files:write`, and `reactions:write`. With `files:write`, Druks uploads the
image of a Druks file to Slack. See [Approvals in
Slack](druks-ui.md#approvals-in-slack). The manifest subscribes the bot to
direct messages, to the rooms that it is invited to, and to joins in those rooms.
It leaves token rotation off and names these URLs:

Events URL:
`https://<webhook-host>/_external/slack/events/`

Interactivity URL:
`https://<webhook-host>/_external/slack/interactivity/`

Redirect URL:
`<endpoint>/api/oauth/callback`

Druks checks each event's signature with the signing secret and refuses an
event older than five minutes. With rotation off, the bot token from the install
and each person's Slack token live until someone revokes them. A person connects
their own Slack account through the same app. See [Chat](chat.md#slack).

The Slack app needs each bot scope and each event of the manifest, and the
Interactivity URL. To give an app what it lacks:

1. Under **OAuth & Permissions**, add each bot scope that it lacks.
2. Under **Event Subscriptions**, subscribe the bot to each event that it lacks.
3. Under **Interactivity & Shortcuts**, set **Interactivity** to on. Then set the
   Request URL to the Interactivity URL.
4. Select **Change access at Slack**. The workspace then approves the
   app again, with the new scopes.

Druks reads `chat:write.customize` from that install. Until then, an agent's
replies show the Slack app's name, not the agent's name and picture.

While the bot token lacks `files:write`, Slack refuses the upload. The images of
the message then go out as links. After the workspace approves the app again, the
next message or edit shows the images.

## Stripe

**Stripe** is in an installation when an enabled app uses it or `druks.toml`
turns it on. See [Services of Druks](#services-of-druks). Paste a secret key on
its card in **Settings → Connections**.

To receive the events of Stripe, add a webhook endpoint in the Stripe
Dashboard:

1. Set the endpoint URL:

   `https://<webhook-host>/_external/stripe/events/`

2. Select the events `payment_intent.succeeded`,
   `payment_intent.payment_failed`, `charge.dispute.created`, and
   `charge.dispute.closed`.
3. Paste the signing secret of the endpoint in **Webhook signing secret** on
   the card.

Druks checks the signature of each delivery with that secret, and refuses a
delivery that Stripe signed more than five minutes before. It acknowledges each
other event of Stripe and publishes nothing for it.
[Stripe facts](writing-an-app.md#stripe-facts) lists the events that Druks
publishes.

## Speech to text

**Speech To Text** is the service that Druks sends voice notes to. It can be a
server that speaks the OpenAI audio API, such as OpenAI, Groq, or a local server.
Connect it from **Settings → Connections** with the server's base
URL, for example `https://api.openai.com/v1`, a key, and a model, for example
`whisper-1`.

Druks checks none of the values when you save the card. You find a wrong key on
the first voice note. Druks sends a note of at most 25 MiB and refuses a
bigger one without a call. Without the card, the agent tells the person to write
instead. See [Chat](chat.md#whatsapp) for what the agent gets.

## Zoom

**Zoom** is a service that people sign in to, with the host `api.zoom.us`. It
is in an installation when an enabled app uses it or `[services.zoom]` in
`druks.toml` turns it on.

1. In the Zoom App Marketplace, build a General app that the user manages.
2. Set the redirect URL: `https://<dashboard-host>/api/oauth/callback`.
3. Add the scope `user:read:user`, which Druks reads the person with, and each
   scope that your apps need, such as
   `cloud_recording:read:list_user_recordings`.
4. Paste the client ID and the client secret on the card in **Settings →
   Connections**.

A Zoom app holds the scopes that its builder gives it, and Zoom gives no token
with fewer. So `zoom` gives no names for `access`: a step writes
`access: [zoom]`, and its box holds each scope of the app. Give the app only
the scopes that your apps need.

To receive the events of Zoom, add an event subscription to the app:

1. Paste the secret token of the app in **Webhook secret token** on the card.
   Do this first, because Zoom checks the endpoint when you add it, and Druks
   answers the check with that token.
2. Set the event notification endpoint URL:

   `https://<webhook-host>/_external/zoom/events/`

3. Select the event **All Recordings have completed**.

Druks checks the signature of each delivery with the secret token, and refuses
a delivery that Zoom signed more than five minutes before. It publishes
`zoom.recording_completed`: see [Zoom facts](writing-an-app.md#zoom-facts).

Zoom keeps the file of a recording on another host than `api.zoom.us`. A
sandbox sends the sign-in only to `api.zoom.us`, so a step lists the recordings
and cannot download a file.

## Calls

Druks answers phone calls on your Twilio numbers. Connect two services in
**Settings → Connections**:

- **Twilio.** Enter your account SID and auth token. Druks checks them with
  Twilio when you save the card.
- **Voice.** Enter the voice model, its API key, and a voice name if you want
  one. Write the model with its vendor, for example `openai/gpt-realtime-mini`
  or `google/gemini-2.5-flash-native-audio`. A voice name is the vendor's name
  for a voice, such as `marin` or `Kore`. Leave it empty to use the vendor's
  default.

On the **Voice** page, an OpenAI model can also name the transcription model,
which writes the caller's words as text. Leave it empty to use
`gpt-4o-mini-transcribe`. Druks checks only that the model's vendor is `openai`
or `google`, the two that the calls server runs.

When you link a number, Druks sets the number's voice URL in Twilio:

Voice URL:
`https://<webhook-host>/_external/twilio/calls/`

Set `urls.webhook_host` or `urls.endpoint` before you link a number. To link
one, see [Chat](chat.md#calls).

The calls server carries the calls. It is not in the default stack. To add it,
see [the calls server](deployment.md#the-calls-server).

## Harnesses

Druks registers two subscription providers, `anthropic` and `openai`. Each
also accepts an API key. Both connect from **Settings → Providers**. The
connection flow stores each credential in Postgres. Druks refreshes a
subscription token on a schedule.

A sandbox holds a placeholder for the subscription token and never the token.
Drukbox fetches the token from the Druks issuer through the sandbox's identity.
The secrets proxy swaps the placeholder on each request to the entry's host. See
[sandbox identities and the issuer](concepts.md#instructions-harnesses-workspaces-and-sandboxes).

Druks does not copy a host login. Each connection is a capability connection for
the requesting account. A connection does not create an account. See
[access control](#public-urls-and-access-control).

Anthropic signs in with `oauth`, the login on the Connect page, or with
`setup_token`. A setup token is a token that `claude setup-token` prints. You
paste it on the Providers page. A setup token lasts one year. It has no
refresh token and carries only the `user:inference` scope. Druks does not
refresh it and shows no quota for it. Druks asks for a new token when it
expires. The Providers page shows a login and a setup token in separate
sections. A person has one of them at a time: the new one replaces the old one.

An `oauth` login expires on a date that Anthropic sets at each sign-in, about
four weeks later. A token refresh does not move it. The Providers page shows the
date. Reconnect before it to start a new login. If the installation now uses
`setup_token`, paste a setup token instead. Three days before the date, Druks sends the
account a notification.

The `[providers.anthropic]` table in `druks.toml` selects the method, `oauth` by
default.

```toml
[providers.anthropic]
sign_in = "setup_token"
```

OpenAI connects through Codex device authorization. Before you connect, open
**Settings → Security** in ChatGPT and enable **device code authorization for
Codex**. In a managed workspace, an administrator must allow it.

A new person connects a model from the model card of Set up Druks. While the shared
defaults run on no credential of the installation, the first model that an admin
connects becomes the shared default. An admin connects a model in the card or in
**Settings → Providers**. See [Connect a model](chat.md#connect-a-model).

A `claude` sandbox reads its placeholder from `ANTHROPIC_AUTH_TOKEN`. With
include apps on, the run starts `claude` with the placeholder in
`CLAUDE_CODE_OAUTH_TOKEN` and the grant's scopes in `CLAUDE_CODE_OAUTH_SCOPES`.
It unsets `ANTHROPIC_AUTH_TOKEN` and `ANTHROPIC_API_KEY`. Claude Code then runs
as a subscription login and loads the subscription's connectors. The Chat
adapter starts with the same variables.

A `codex` sandbox reads its placeholder from `CODEX_SUBSCRIPTION_TOKEN`. The
Codex run wrapper writes `~/.codex/auth.json` from that variable before the
command. The file carries the account id, the sentinel refresh token
`druks-placeholder`, and an unsigned id token with the account id, the plan, and
the email. Codex sends the placeholder to `chatgpt.com` on every request.

Codex never refreshes it. The one refresh that it attempts after a 401 fails on
the sentinel. The turn then ends. The real refresh token and id token stay in
Postgres. With include apps off, a Codex run gets `features.apps = false`.

An API key never enters the sandbox. Druks gives the key to Drukbox as a
secret entry when it creates the sandbox. The sandbox holds a placeholder in
the variable that the entry names. The CLI reads it from the environment. The
Drukbox secrets proxy swaps the placeholder for the key in the entry's header
on each request to the entry's host.

| Harness | Credential | Variable | Host | Header |
| --- | --- | --- | --- | --- |
| `claude` | Anthropic subscription | `ANTHROPIC_AUTH_TOKEN`, moved to `CLAUDE_CODE_OAUTH_TOKEN` with include apps on | `api.anthropic.com` | `Authorization: Bearer` |
| `codex` | OpenAI subscription | `CODEX_SUBSCRIPTION_TOKEN` | `chatgpt.com` | `Authorization: Bearer` |
| `claude`, `pi`, `opencode` | Anthropic API key | `ANTHROPIC_API_KEY` | `api.anthropic.com` | `x-api-key` |
| `pi`, `opencode` | OpenAI API key | `OPENAI_API_KEY` | `api.openai.com` | `Authorization: Bearer` |
| `codex` | OpenAI API key | `CODEX_API_KEY` | `api.openai.com` | `Authorization: Bearer` |
| `opencode` | Key of an added provider | The provider's key variable, for example `INFOMANIAK_API_KEY` | The host of the provider's API URL | By the provider: `Authorization: Bearer`, `x-api-key`, `api-key`, or `x-goog-api-key` |

The `ANTHROPIC_AUTH_TOKEN` and `OPENAI_API_KEY` entries come from the Drukbox
catalog. Druks declares the other entries with their host and header.

The Compose stack runs the secrets proxy on every provider but docker-sbx. See
[the secrets exchange and the secrets proxy](deployment.md#the-secrets-exchange-and-the-secrets-proxy).
Without it, Drukbox refuses the sandbox. The call then fails.

**Add provider** lists the providers that OpenCode runs on one API key, by their
Models.dev ID: `amazon-bedrock`, `azure`, `cloudflare-workers-ai`, `deepseek`,
`fireworks-ai`, `google`, `groq`, `hetzner`, `huggingface`, `infomaniak`, `minimax`,
`mistral`, `moonshotai`, `nebius`, `openrouter`, `ovhcloud`, `scaleway`, `stackit`,
`togetherai`, `vercel`, `xai`, and `zai`. Druks keeps the name, the documentation
URL, the API URL, the key variable, and the key header of each one. The model names
come from Models.dev. Druks reads them when you save the key, and again once a day.

Druks lists a model only when the model calls tools and uses the SDK and the host of
its provider. Azure thus lists no Claude model, and Amazon Bedrock lists no model of
its `bedrock-mantle` host. Amazon Bedrock takes a Bedrock API key, not AWS access keys.

The key form has a field for the key and a field for each setting of the provider.
A setting is a variable that the API URL names, for example `INFOMANIAK_PRODUCT_ID`
or `AZURE_RESOURCE_NAME`. A setting is not a secret. A setting value is a name,
not a URL: letters, digits, `.`, `-`, and `_` only. **Save** asks the provider for its
model list with the key first, and refuses the key when the provider answers 401. Any other
answer lets the key through, because some providers have no model list at their API URL.
Then **Save** stores the key and the settings, and adds the provider and its model list. When you remove the key, Druks
removes the provider.

Provider details show the documentation URL and the API URL that Druks keeps. When
an agent runs, OpenCode selects the endpoint. The secrets proxy writes the key only
on the host of the API URL. The key works on every path of that host. For Cloudflare
Workers AI and Infomaniak, the host is the general API of the vendor, so make a token
that permits only AI.

Provider rows show the access state, and the weekly quota when Druks has it. Open
**Manage** for the credential controls and the last refresh of the subscription token.
**Manage** also shows the 5-hour quota when Druks has it, and the timestamp of each
model list that you see. The weekly quota stays in the provider row.
Anthropic and OpenAI fetch separate model lists. Druks reads one shared list over
the API key, and one list for each type of login. People with the same type of login
use the same list, so Druks asks the provider once for all of them. All Claude logins
are one type, and pasted setup tokens are another. For ChatGPT, each plan, such as
Plus, is a type. A person with a login chooses from the list of its type. When the
provider has no key, a person with no login sees the list of the unattended account's
login.
A ChatGPT plan gets the list for the Codex version in the lock of the
[agent toolchain](writing-an-app.md#declare-the-sandbox-environment). ChatGPT
refuses a model that is not in the list of the Codex version that runs it. So a
sandbox base that carries an older Codex can refuse a model from that list.
Added providers read their model list from Models.dev.

Codex reports tokens and no cost, so Druks computes the cost of a Codex call from the
OpenAI prices on Models.dev. It reads them with the OpenAI model list: when you
connect OpenAI, and once a day. When Models.dev gives a model no price, a workflow call
on it records its tokens and no cost, and a chat turn on it records a cost of 0.

**Usage** ends with Druks spend for today, in the installation timezone: a table
and a chart of spend per hour. The `anthropic` and `openai` rows count your own
workflow runs and chat turns on your subscriptions. A provider added by key gets a
row when someone ran on its key today. That row counts every run and chat turn on
the key, whoever ran it, because the key belongs to the installation.

Druks polls subscription usage every five minutes, with intervals up to one hour
while values stay unchanged. An exhausted window waits for its reset unless an
agent call finishes on the subscription. Manual refresh keeps a 60-second
minimum between polls. Druks deletes a usage reading 30 days after it takes it.

When a provider refuses an agent call for a usage limit, Druks takes a new usage
reading of the subscription, unless it has one from the last minute. An exhausted
window of the whole account stops every model. An exhausted window of one model
stops only that model. The call waits for the latest reset among the exhausted
windows that stop its model, however far that reset is. It runs again in the
minute after that reset, and the run shows that time. For OpenAI, the provider's
own answer decides: whether the account is allowed, and when a model is
available again. A call that the provider refuses again waits in the same way.

While a call waits, Druks reads the usage again each hour. Each reading gives
the time again. When the time changes, the run shows the new time, and the call
waits for it. The call runs at once when a reading shows no exhausted window
that stops its model. If you sign in to another account for the agent's provider
during the wait, the call runs at once. A change to the agent's model or billing
during the wait does the same. A sign-in that stops working during the wait does
not end the wait. Sign in again before the time that the run shows. If the
sign-in still does not work at that time, the call fails. A run that a chat
started reports the wait in that chat, and reports each new time. When the time
is more than six hours away, Druks sends the **Run waits for a usage limit**
[notification](#notifications).

When the reading shows no exhausted window that stops the model, or the reading
fails, Druks looks again after five minutes, and the run shows that time. If the
second reading shows none either, the call runs one more time. A second refusal
in a row that no reading explains fails the call. A call that an API key bills
has no usage reading, so it also waits five minutes and runs one more time. A
subscription that signs in with a setup token has no usage reading either, so
Druks cannot know when its limit resets. A call that the provider refuses on
such a subscription fails at once.

With the `claude`, `codex`, and `opencode` harnesses, the call after the wait
continues the session of the call that the provider refused, when that call left
a session and the agent does not drive the browser of one site. The agent keeps
its conversation and
the results of its tools, so it does not do that work again. The wait releases
the agent's box, and the call runs on a new one. Before the box goes, Druks saves
the files that the agent wrote in its work folder, `~/work`, up to 100 MiB in
all. When the call after the wait continues the session, Druks puts the files
back in the new box before the call starts. A call that starts a new session
gets no files. Druks does not save its checkouts, `~/work/repo` and
`~/work/related`: a change there that the agent did not push is gone. When the
files take more than 100 MiB, or Druks cannot save them or put them back, the
call runs without them, and the Druks log says why. Druks keeps the saved files with the artifacts of the call on the
Druks server, beside its session. They can hold a secret that the agent wrote to
a file. A call inside a step does not wait for a usage limit, so it saves no
file. With `codex`, the call
continues the session only on the same account. On another account, or after a
change between a subscription and an API key, the call starts a new session.

The `claude` and `codex` CLIs run on their own vendor's subscription or key.
`pi` runs on an Anthropic or OpenAI key only. `opencode` runs on an API key only,
for Anthropic, OpenAI, or an added provider. OpenCode uses only the
provider of the agent's model.

The sandbox of an agent on an added provider holds the placeholder of the key
in the provider's key variable. OpenCode reads the key from that variable. Each
setting is a plain variable of the sandbox. Azure runs a deployment by its name.
OpenCode sends the Models.dev model ID, for example `gpt-5.1`, so give the
deployment that name. A model ID is `provider/model` for each harness, for example
`openai/gpt-5.5`. The harness menus disable `opencode` and `pi` until an admin
saves an API key for a provider that the harness runs.

`paths.harness_config_root` points at optional CLI configuration that Druks
carries into sandboxes. The installer creates the root. Compose mounts it
read-only at `/harnesses`. Claude, Codex, and OpenCode each read their named
directory:

```text
~/.config/druks/harnesses/
├── claude/
│   ├── .claude.json
│   ├── CLAUDE.md
│   ├── settings.json
│   └── plugins/
├── codex/
│   ├── AGENTS.md
│   └── config.toml
└── opencode/
    └── AGENTS.md
```

Missing files are optional. Druks copies no credentials file. It removes the
`mcpServers` block from `.claude.json` before the copy. MCP credentials are
sandbox entries. Provider credentials do not belong in this root. Pi does not
read it.

Nobody answers a question in a workflow call. An OpenCode call thus allows every
action and has no `question` tool. Claude and Codex calls run with their
permission prompts turned off.

The default harness, model, billing, effort, and timeout live in **Settings →
Instructions**. Each instruction can override each of them on its app's page.
**Unattended runs use** names the default account.

Shared execution settings select subscription or API key billing. Subscription
billing uses the run account's subscription. API key billing uses the
installation key. If its selected credential is missing, a call refuses before
Druks provisions a VM.

### Configured providers

`druks.toml` can give the installation a provider of **Add provider**, so that
nobody opens **Settings → Providers**. The table name is the Models.dev ID of the
provider. `model` is the provider's own ID of the model:

```toml
[providers.openrouter]
model = "anthropic/claude-sonnet-5.6"
```

The key is the secret file `providers.openrouter.api_key` in `DRUKS_SECRETS_DIR`.
Druks puts the provider ID before the model, so the agents run
`openrouter/anthropic/claude-sonnet-5.6`.

A table can name each provider of **Add provider** that has no setting. The API
URLs of `amazon-bedrock`, `azure`, `cloudflare-workers-ai`, and `infomaniak` need
settings, so add them in **Settings → Providers**. The keys of `anthropic` and
`openai` also come only from **Settings → Providers**. `[providers.anthropic]`
keeps only `sign_in`.

At startup, before DBOS launches, Druks stores the key as the installation's key
at the provider, and adds the provider. The key from the file replaces a key that
an admin pasted. Druks reads the model list from Models.dev when the provider has
no list, or when its list does not have the model. When Models.dev does not
answer, Druks logs it and starts, and the list holds the configured model. The
daily refresh then reads the full list. The list always keeps the configured
model and the model of the shared defaults. A start with the same files changes
nothing.

While the shared defaults run on no credential of the installation, the first
table in `druks.toml` sets them: its model on `opencode`, with API key billing.
When they run on a credential, such as the subscription of an admin, they stay.
They also stay when you change `model`, because they run on the key already. An
admin selects the new model in **Settings → Instructions**.

**Settings → Providers** shows the key as **Managed by configuration**. It offers
no **Replace** and no **Remove**. To change the key, change the file and restart
Druks. When you remove the table and the file, the next start removes the key and
the provider. A key that an admin pasted for another provider stays. The shared
defaults then run on no credential, so the next model that an admin connects
becomes the shared default.

Druks does not start for one of these entries. The error names the entry and
never shows the key.

- A model and no key file, or a key file and no model.
- A provider that **Add provider** does not list, or that needs settings.
- A `model` or an `api_key` for `anthropic` or `openai`.
- An `api_key` in `druks.toml`. Write it in the secret file.
- A field other than `model` and `api_key`.

## Sandboxes

| Key | Purpose |
| --- | --- |
| `sandbox.service_url` | Drukbox API base URL. An empty value disables sandbox-backed execution |
| `sandbox.service_token` | Drukbox API token. A [secret](#secrets) |
| `sandbox.timeout` | Control-plane request timeout. The default is 180 seconds. A request for a template waits up to an hour |
| `sandbox.image` | Optional image override. If it is empty, Drukbox uses the default image of the provider. On `docker`, that is the Druks sandbox image of the installed [channel](deployment.md#channels). The override applies only on the provider of the default [machine](#machines) |
| `sandbox.registry_host`, `sandbox.registry_username`, `sandbox.registry_password` | Access to private sandbox images on one registry host, for example `ghcr.io`. Set the three together. The password is the secret [`REGISTRY_PASSWORD`](#secrets-of-an-installation). See [Drukbox](https://github.com/getdruks/drukbox/blob/main/docs/deploy.md#private-image-registry) |
| `sandbox.template_repository` | The repository path on that host where Drukbox publishes sandbox templates. The exe provider requires it |
| `[sandbox.host_limits]` | Hosts per provider, one `<provider> = <count>` line each, for example `exe = 28`. A provider not named has no limit. At the limit Drukbox refuses a create. The run then waits for a slot in the phase `queued_for_vm`, up to one host lease |
| `sandbox.proxy_url` | The secrets proxy, at the address that a sandbox dials. The docker shape sets the gateway of Docker's `bridge` network, by default `http://172.17.0.1:8880`. docker-sbx leaves it empty. A sandbox that sends through the proxy reaches `/mcp` at `https://druks.internal/mcp` ([`urls.mcp_url`](#public-urls-and-access-control)) |
| `sandbox.issuer_url` | The issuer base URL that the secrets exchange dials. The default is `http://127.0.0.1:8001`. For a Drukbox on another server, set the address of the Druks host that Drukbox reaches. The installer then serves the issuer route there ([the issuer listener](deployment.md#the-issuer-listener)) |

`DRUKS_SANDBOX_KEYS_DIR` sets the per-host SSH private-key directory. It has
no `druks.toml` key.

`[sandbox].provider` accepts each Drukbox provider name. `docker` selects the
local install shape, `exe` selects the exe.dev + tailnet shape, and every other
name selects the generic remote shape. Druks creates each box and each sandbox
template on this provider, except a box on a [machine](#machines) and a sandbox
that names its own provider. The browser runs on `docker`. Druks does not reuse a
template built on another provider, so run `druks sandboxes build` after the
provider changes. With no value, Drukbox uses its default provider, and Druks
cannot tell which provider built a template. When two providers then hold a
template of one script, Druks uses neither. Provider-specific credentials and
host options live in `[sandbox.<provider>]`. Drukbox interprets them. See
[deployment](deployment.md) or [full local setup](full-local.md) for the
topology.

### Machines

A machine is a provider and an optional size. Declare one to give a box a size,
or to run it on another provider than `[sandbox].provider`. The installer
declares none.

```toml
[sandbox]
provider = "docker-sbx"

[sandbox.machines.big]
provider = "docker-sbx"
cpu = 8
memory_gb = 16
```

| Key | Purpose |
| --- | --- |
| `sandbox.machine` | The name of the default machine. Without it, the default machine is `sandbox.provider` at the provider's default size |
| `sandbox.machines.<name>.provider` | Required. The Drukbox provider |
| `sandbox.machines.<name>.cpu`, `sandbox.machines.<name>.memory_gb` | The size of the machine. Without them, the box has the provider's default size |
| `sandbox.machines.<name>.instance_type` | The provider's type of server, for a provider that sizes by type, such as Hetzner. A machine with a type takes no `cpu` or `memory_gb` |

`druks.toml` is the only place that gives a box its size. Druks sends the
provider and the size of a box's machine to Drukbox. A box gets its machine
this way:

- A box whose sandbox names a provider, such as the browser's `docker`, runs on
  that provider at the provider's default size, because its template comes from
  there.
- A rig that names a machine runs on that machine. A repository names the
  machine of its rig in its [configuration](#repository-configuration), as
  `rig.machine`.
- Every other box runs on the default machine: the box of every workflow's agent
  call, Chat's box, and a rig that names no machine.

Druks does not start when `sandbox.machine` names a machine that
`[sandbox.machines]` does not declare. When a rig names such a machine, also with
no machines declared, the profile of its repository fails with an error that
lists the machines. When `druks.toml` loses a machine that a profiled rig names,
each agent call that can use the rig fails with the same error, and
`druks doctor` names the repository. Drukbox refuses a size that the provider
cannot honor when it creates the first box.

A template boots only on the provider that built it. Machines on one provider
share its template. `druks sandboxes build` builds each declared sandbox on the
provider of the default machine, and a sandbox that names its provider on that
provider. `sandbox.image` is the base image on the provider of the default
machine. On another provider, a template builds on that provider's default
image. Drukbox's default docker image is the Druks sandbox image.

A box starts no build. When its template is missing, its run fails with an error
that names `druks sandboxes build`, so run the command after the default machine
moves to another provider. A rig differs: Druks builds the template of a rig on
the provider of the rig's machine. Drukbox refuses a build on a provider that
builds no templates. The build then fails with Drukbox's answer, which names the
provider, so the default machine needs a provider that builds templates.

## Browser

### Browser profiles

A browser profile is the login of one owner for one site. A profile for
`atlas.example` serves `atlas.example` and each subdomain
of it, for example `www.atlas.example`. A profile for `www.atlas.example` does
not serve `atlas.example`. A site is a host name. Druks refuses an address of
numbers, such as `10.0.0.5`, because it has no subdomains.

A profile belongs to one person, or it is a shared profile:

- **Your own profile.** Only you see it, sign in to it, change it, and delete
  it. An admin has no part in another person's profile. A person has at most one
  profile for a site.
- **A shared profile.** It belongs to the installation. A person who has no
  profile of their own for the site uses it. Only an admin makes it, signs in to
  it, changes it, and deletes it. Each person sees it, with its state. A site
  has at most one shared profile.

Druks keeps one browser state for each person, and one for the shared profiles.
The state holds the cookies and the storage of each site that its owner signed
in to. A profile uses a part of that state: each cookie that a page of its
site gets, and the storage of its site. The sign-in window opens with the whole
state of its owner. So a sign-in service that the owner used for one profile is
still signed in when the owner signs in to the next one. The shared profiles
have one owner, so an admin signs in to a shared profile with an account that
each admin may use. The browser of an
agent gets only the parts of the profiles that the agent can use. It gets the
login of a sign-in service on another domain only when that service has a
profile of its own that the agent can use. When you delete a profile, Druks
also drops what it kept of a sign-in service.

You manage profiles in **Browsers**. Each person makes profiles of their own and
signs in to them. An admin makes a shared profile with **New profile** and the
**Shared** switch. A profile does not change between shared and your own. Delete
it and make it again.

A browser reaches public addresses only. Drukbox loads rules into every browser
container, the sign-in window and each borrow, before Druks gets the container.
The rules block each IPv4 address that is not global, and multicast. It is the
rule of the secrets proxy. They also block all IPv6. So a browser does not reach
the Druks box, another sandbox, the cloud metadata address, or your private
network. An app whose site is on a private address, for example an intranet
page, cannot open it. DNS is not blocked, because the resolver of a container is
often on a private address.

The one exception is an egress proxy on a private address. Set
`DRUKS_BROWSER_PROXY_ADDRESS` in `.env` to its address and port, for example
`172.17.0.1:8080`, and run `docker compose up -d drukbox`. A browser that starts
after that reaches that address at that port only. A proxy on a public address
needs no entry.

When Drukbox cannot load the rules, the browser does not start. See
["nft could not load the ruleset"](troubleshooting.md#nft-could-not-load-the-ruleset).

**Read only** on a profile makes the browser drop each request that is not a
GET. It is on when you make the profile. A browser is also read only when the
app declares `read_only=True`.

The code of an app borrows a browser for one site. Druks then finds the one
profile for the account of the workflow:

1. The account's own profile for the site.
2. With no own profile, the shared profile for the site.

An own profile wins over a shared one in every state. Among profiles of the same
kind that fit the site, the profile for the longer site wins. When the own
profile is Stale or Needs login, Druks does not use the shared profile. The run
stops with an error, unless its agent asks the person, as described below. The
unattended account follows the same rule. Its scheduled runs use its own profile
first, then the shared one.

The agent of a chat, and the agent of a step of a manifest file, gets more than
one login. Its first browser holds the logins of its person, and a second
browser holds the shared logins. See [Browser](chat.md#browser).

The agent of a workflow that a person stands behind uses a profile of that
person only after the person allows that workflow. The first time, the workflow
waits with a question that names the workflow and the site. When the profile is
Ready, the person selects **Allow**. When it is not, the question links to the
sign-in window, and the sign-in is also the Allow. When the person has no
profile for the site and no shared profile is Ready, Druks first makes a profile
for the person. After the answer, the step runs again from its start. When the
person deletes the profile instead, the step also runs again, and it asks for
the profile that it then needs. Druks keeps the Allow on the profile for that
workflow, so a later start by the same person does not ask. Each other workflow
asks for its own Allow. A shared profile that is Ready needs no Allow. A
workflow that no person stands behind asks nothing, and it uses only the shared
profiles.
[An instruction that drives a browser](manifest-files.md#an-instruction-that-drives-a-browser)
says which workflows these are. Code of an app that borrows a browser also asks
nothing.

A profile has one of three states:

- **Needs login.** Nobody has signed in yet.
- **Ready.** A run can borrow the profile.
- **Stale.** A run found that the site signed the profile out. Druks marks the
  profile that the run used. An agent in a chat also marks the person's own
  profile. Select **Log in** under **Needs attention**.

An agent in a chat uses a profile after the person allows it in that chat. Each
profile lists the chats that you allowed. See [Browser](chat.md#browser) for
permissions and recordings.

**Delete** removes the stored state and closes an open sign-in window. Druks
keeps the row with a deleted mark. You can make a new profile for the same site.

The upgrade to profiles that belong to one person deleted each browser profile
from before. Each person signs in again. An admin makes each shared profile again.

An installation whose [egress proxy](#egress-proxy) is on a private address, such
as `172.17.0.1:8080`, also sets `DRUKS_BROWSER_PROXY_ADDRESS` in `.env` at the
upgrade. Until then, a browser does not reach the proxy.

### Egress proxy

| Key | Purpose |
| --- | --- |
| `browser.proxy` | Browser egress proxy. A [secret](#secrets). With no value, the browser uses the box IP |
| `browser.proxy_scope` | The launches that use the proxy. `login` (the default) is the login window only. `all` is the login window and every borrow |
| `browser.timezone` | Timezone of the proxied browser (IANA zone). An empty value keeps the container default |

The secret `browser.proxy` sends the browser through an HTTP proxy. The
browser then leaves from a different IP than the box. `browser.proxy_scope`
selects the launches that use the proxy. There are three modes:

- **No proxy.** Leave `browser.proxy` empty. The login window and every
  borrow use the box IP.
- **`login`**, the default. Only the login window uses the proxy. Borrowed
  sessions keep the box IP. Use it for a sign-in flow that refuses a login from
  the box IP. The box IP is sufficient after Druks saves the profile.
- **`all`.** The login window and every borrow use the proxy. Use it for a site
  that must see one IP for the login and for each later visit. The browser of a
  chat uses the proxy too, and so does the browser of a step of a manifest file.
  Each opens each address, and the rules of its container do not see what the
  proxy reaches. Thus, use an exit that reaches no private network. A borrow
  in app code with no site keeps the box IP.

If you set the proxy and the exit is not available, the browser fails. It does
not use the box IP in its place.

The value can include a user name and password (`http://user:pass@host:port`).
The browser authenticates the proxy. You do not need an external relay.

Druks does not run the exit. You supply the exit and set this value to it. There
are two common types.

**Your own connection.** Do these steps:

1. Install Tailscale on a home device.
2. Make the device an exit node in the Tailscale app.
3. Add a `tailscale/tailscale` container to the deployment in userspace mode.
4. Set `TS_USERSPACE=true`.
5. Set `TS_OUTBOUND_HTTP_PROXY_LISTEN=:8080`.
6. Set `TS_EXTRA_ARGS=--exit-node=<your-device>`.
7. Add `DRUKS_BROWSER_PROXY=http://172.17.0.1:8080` to the secrets
   section of `.env`.
8. Add `DRUKS_BROWSER_PROXY_ADDRESS=172.17.0.1:8080` to `.env`. The exit is on
   a private address, so the browser needs this entry to reach it.

The browser then leaves from your home connection. The box keeps its own IP for
all other traffic. This exit needs no user name or password. With scope `all`,
scheduled borrows need a running exit device.

**A rented static-residential (ISP) proxy.** First make sure that a detection
service does not already know the IP as a proxy. Then set the secret to the proxy
with its user name and password:
`DRUKS_BROWSER_PROXY=http://user:pass@isp-host:port`.
An ISP IP passes the datacenter-ASN check. A detection service can still find it
and mark it as a proxy.

`[browser].timezone` sets the timezone of the proxied browser. Use an IANA
zone name, for example `Europe/Madrid`. The browser reports a region. The IP also
has a region.

Set both to the same region. Some sign-in flows compare these values. If the
two regions are different, a flow can refuse the login. The timezone applies to
the same launches as the proxy. If you do not set it, the browser keeps the
container default timezone.

## Notifications

Druks sends each notification to one account. The bot of the
[Slack card](#slack) posts it. Connect Slack first. A message that asks for an
answer has buttons. The card's signing secret authenticates the button clicks
that Slack sends back.

Druks sends these notifications:

- **Subscription disconnected.** The provider ended a subscription's login.
  Druks then disconnected it. Reconnect it in **Settings → Providers**.
- **Service signed out.** A service ended a person's sign-in to it. That person
  gets the notification. Connect the account again in **Settings → Connections**.
- **Login expires soon.** An Anthropic login expires in three days or less. The
  notification gives the time in your timezone.
- **Run failed.** A run with no active chat failed. Either no chat started it,
  or someone deleted its chat. Druks notifies the run's owner and links to the
  run's page. A run with an active chat reports its failure in that chat. A run
  that a schedule started in a chat does both.
- **Run waits for a usage limit.** A run with no active chat waits more than six
  hours for a provider's [usage limit](#harnesses). The notification gives the
  day and the time that the run continues, in your timezone, and links to the
  run's page. Druks sends it again when that time changes and is still more than
  six hours away. A run with an active chat reports the wait in that chat. A run
  that a schedule started in a chat does both.
- **Workflow finished.** A workflow finished in a web chat that Druks
  [made for it](chat.md#start-a-workflow-from-a-chat). The notification links to
  that chat, where the agent gives the result. A question, a failure and a wait
  for a usage limit of such a workflow also send their notifications.
- **Run waits for an answer.** A run with a subject and with no chat parked
  on a gate. For a gate that you answer in Druks, the notification has buttons
  and a link to the run. A run that a chat started asks in that chat. A question
  that names an [approver](writing-an-app.md#wait-for-input) notifies the approver
  instead, also when another account's chat started the run. A run that reports
  its status asks in the thread of that message. See
  [Waits and the end](writing-an-app.md#waits-and-the-end). A notification that
  Druks cannot deliver does not end the wait or fail the run.
- **Status.** A workflow with no chat that reports its status keeps
  it in one message that Druks edits as the work continues. See
  [Report status](writing-an-app.md#report-status).
- **Shared browser profile signed out.** An agent in a chat, or in a step of a
  workflow, found the shared [browser profile](#browser-profiles) of a site
  signed out. Each admin gets the
  notification, at most once a day for each profile until an admin signs in to
  the profile again.

The notification of a run's question, of its failure, or of its wait for a usage
limit opens with a card. The card shows the app, then what the run is about, such
as a repository or an email. The run of an agent's task shows its item if it has
one, then its task on one short line. Another run with no subject shows its app
alone. When nobody answers a question in time, the run fails. Its notification says
`Failed: Nobody answered the question in time.`

**Settings → Preferences → Notifications** chooses where the bot sends your
notifications:

- **A Slack channel.** The bot must be a member of the channel. If the bot
  leaves the channel later, or someone archives or deletes the channel, the bot
  sends the notification to your direct message instead.
- **A Slack direct message.** The direct message is the default. The bot needs your linked
  Slack account. See [Link your account](chat.md#link-your-account).

A run without an account, such as a scheduled run, belongs to the default
account. That account gets its notifications. The [Inbox](concepts.md#inbox)
shows open questions, notices that need action and updates with or without Slack.
A notification links to the dashboard only when `urls.endpoint` is set.

## MCP servers

`DRUKS_MCP_CATALOG` points to a JSON catalog of server definitions. Druks loads
this catalog at startup. The packaged catalog contains an empty `mcpServers`
map. Thus, a new installation has no built-in servers. A deployment can point
`DRUKS_MCP_CATALOG` to a mounted file with its defaults.

Druks always loads a catalog. A missing catalog stops startup. Catalogs
contain definitions, not tokens.

`DRUKS_MCP_DIRECTORY` points to the directory of MCP servers that the dashboard
offers to add. The directory is a JSON file that maps each server name to the
server's `title`, `description`, and `url`. The packaged directory lists
vendor-hosted servers:

```json
{"grafana": {"title": "Grafana Cloud", "description": "Dashboards and alerts.", "url": "https://mcp.grafana.com/mcp"}}
```

Every listed server signs in with OAuth. Druks registers its client with
dynamic client registration, or signs in through the Druks service that owns
the host, such as GitHub. When the authorization server has no dynamic client
registration, an admin registers a confidential client at the provider and
sets it at **OAuth client** on the server's page. The form shows the redirect
address to register. A new client ID ends the sign-ins of the server. A new
secret for the same client ID keeps them.

An admin manages the servers in **Settings → MCP**. **Add server** shows the
directory. **Custom server** adds a server that is not listed. A
custom server can sign in with OAuth when it publishes OAuth discovery
metadata. It stays off until **Connect**. Authentication is one of:

- A key for everyone, which Druks keeps in the vault. Druks sends the key as a
  bearer token, or in the header that the admin names. **Change the key** on
  the server's page replaces it. A catalog entry with
  `"auth": {"type": "static"}` gets its key with **Set the key**. While a server
  that is on has no key, every workflow that gets it fails.
- A key for each person. Add the server with **Each person's own key**. Each
  person then sets their key on the server's page. Their workflows send that
  key. A workflow that no person starts uses the default account's key. Druks
  does not put the server in the sandbox of a person who set no key.
- One OAuth account for everyone, which requires `urls.endpoint`. The provider
  redirects to `<endpoint>/api/mcp-servers/oauth/callback`. A provider that
  allow-lists redirect hosts, such as Atlassian, must list that URL. While a
  server that is on has no connection, every workflow that gets it fails.
- An OAuth account for each person. Each person selects **Connect** on the
  server's page. Druks does not put the server in the sandbox of a person who
  did not connect. The agent call manifest records the server as declared but
  not delivered.

A connect requests every scope that the server advertises. A provider can
refuse consent for a scope that the organization did not enable. Atlassian
then shows an empty consent page.

A Disconnect, or the removal of the server, ends the connection in Druks at
once. When the server's authorization server publishes a `revocation_endpoint`,
a background task then revokes the connection's refresh token there. The task
tries again for about four minutes while the provider does not confirm. After
that, the connection has ended only in Druks. A connection made before Druks
kept that endpoint also ends only in Druks. Connect it again to change that.

**Permissions** on the server's page reads the
advertised scopes from the server. Untick the scopes that no agent needs and
save. Druks then requests the ticked scopes at each connect. The page shows
their count. **Use all** returns to the full list. If the ticked
scopes miss one that a tool needs, the tool fails with `insufficient_scope`.
Tick the scope and reconnect.

A service can own the host of an OAuth server. GitHub owns
`api.githubcopilot.com`, Jira owns `mcp.atlassian.com`, and Linear owns
`mcp.linear.app`. Such a server uses the service's credential:

- GitHub has sign-ins. Each account uses its own GitHub sign-in. **Connect**
  opens it. Druks refuses a connection for everyone.
- Jira and Linear hold a pasted login. When the service is connected, the runs
  of the default account send that login. A run that no person starts uses the
  default account. Thus, scheduled runs act as the service's login. Every other
  Jira account connects its own OAuth grant. Every other Linear account uses its
  own Linear sign-in. **Connect** opens it. The Linear connection needs its OAuth
  app for these sign-ins. When the default account also signs in at Linear, its
  runs use that sign-in in place of the login. Scheduled runs then act as that
  person. Atlassian accepts the Jira login only after an organization admin
  enables API token authentication for its MCP server.

Druks gives OAuth discovery and client registration 30 seconds in total.
A timeout names the stage that was pending. Retry the connection.

Druks delivers enabled servers through the selected harness unless an app
workspace declares a server with the same name. Each OAuth bearer and
each secret header is a Drukbox entry behind a vault row. The sandbox holds a
placeholder under a derived variable. The harness configuration names that
variable. The secrets proxy swaps the placeholder only for the server's host.

The Druks issuer answers the value from the row that Druks bound when it
created the sandbox. A pasted token reaches a running sandbox within five
minutes. A server that someone enables after that gets no entry in a running sandbox. The
API never returns a token.

### OAuth grant identity

At connect and reconnect, Druks records the provider account behind an OAuth
grant. It tries these sources in order:

1. The ID token in the token response. Druks checks its issuer, audience,
   time claims, and nonce. The token comes directly from the token endpoint
   over TLS. Thus, Druks does not check its signature.
2. The userinfo endpoint, if it is on the identity issuer's origin. Druks
   does not follow redirects.

Druks stores the issuer, the `sub` claim, the source, and the name and email
if they are present. It stores `email_verified` only if the provider sends a
Boolean.

`identity_status` is `resolved`, `unavailable` if the provider has no source, or
`failed`. A failed lookup does not change the connection.
`identity_error` records the reason for a failed lookup, such as an HTTP
status or an invalid identity response. It contains no provider response
body or token. The log carries the underlying error. A reconnect records a
new outcome.

The identity comes from the authorization server itself if it offers `openid`.
It comes from the OpenID provider at the origin root if that provider has the
same authorization and token endpoints. If a provider offers `openid`, Druks
adds `openid`, `email`, and `profile` to the requested scopes. It registers its
client with the same scopes.

Druks stores the `scope` field of the token response as the granted scopes.
If the field is missing, the provider granted the requested scopes. If the
field is missing and Druks requested no scopes, the value is `null`. These
facts do not change account ownership or login. Druks uses them to find the
account of a Jira person who moves a ticket. Software Factory uses them for a
Jira assignee. See
[ticketing integrations](#ticketing-integrations).

## Skills

An admin adds skill collections in **Settings → Skills**, in a signed-in
session. A token cannot add them. A collection comes from one of two places:

- **A repository on GitHub, GitLab.com, or a Forgejo host.** A private GitHub
  repository needs the GitHub App installed on it. A GitLab project needs the
  [GitLab](services/gitlab.md) card, with a token that can read the project. A
  repository on any other host needs the [Forgejo](services/forgejo.md) card of
  that host. **Sync now** reads the repository again.
- **A folder on the admin's computer.** **Upload a folder** opens the folder
  picker of the browser. The browser sends only each folder that holds a
  `SKILL.md`, with everything under it, so a `.git` or `node_modules` folder
  beside the skill folders stays on the computer. When the picked folder is
  itself a skill, the browser sends all of it. One upload is at most 25 MB and
  1000 files.
  The collection takes the name of the picked folder, and a second folder with
  that name is refused. **Upload again** on its card replaces its skills with
  the folder that the admin picks then.

A repository also syncs on each push to its default branch when Druks receives
the push events of the repository: from the GitHub App, from a
[GitLab webhook](services/gitlab.md#receive-the-events-of-a-project) with
**Push events**, or from a
[Forgejo webhook](services/forgejo.md#receive-the-pushes-of-a-repository). A public GitHub repository without the App syncs only with
**Sync now**. Druks starts the sync when no push has come for five seconds, and
at the latest a minute after the first push, so a burst of pushes costs one
sync. A sync that a push starts and that Druks refuses, or that cannot reach the
repository, keeps the skills of the collection. Each admin then gets a
notification with the reason at most once in 24 hours for each collection.
[Updates in the Inbox](concepts.md#inbox) shows the latest cause until the
collection syncs again.

Each skill is a folder with a `SKILL.md`. The `name` in its frontmatter names
the skill, or else the name of its folder. Skill names are unique across all
collections. A new read of a collection updates the skills that keep their
names, adds the new ones, and removes the files of the ones that are gone. A
skill that changes its name is removed and added again, so it is enabled again.
Druks checks every path and every name before it writes a file. If a write
fails on the disk, the skills already written stay.

`DRUKS_SKILLS_DIR` selects the shared writable directory. Its default is
`<DRUKS_DATA_DIR>/skills`.

A call receives the enabled skills that it requests. If it requests none, it
receives each enabled skill. An instruction that lists its skills, as each
instruction of a manifest file does, receives exactly those. If one of them is
not added or is disabled, the call fails before its sandbox starts. A Software
Factory build requests the recommended set from the repository profile. A call or a chat turn that runs as an agent,
such as a [task run](chat.md#tasks), receives only the enabled skills that its
agent picks. It receives none when the agent picks none.

Druks uploads no other installed skill. The capability manifest records the
delivered set for each agent call. OpenCode loads a skill only when the
frontmatter of its `SKILL.md` has a `name`, and it lists the skill to the model
only when it also has a `description`.

Before each turn of a conversation with an agent, Druks copies those skills into
the agent's sandbox. Druks removes from the sandbox each skill that it copied
earlier and that the agent no longer gets. A skill that an admin removed from
Druks is one of them. A chat without an agent gets no skills.

## Credential custody and secrets at rest

Druks keeps the credentials of providers, services, and MCP servers in one
table, the vault. A vault row has a kind, an audience, and an encrypted mapping
of secrets:

| Kind | Audience | What the row keeps |
| --- | --- | --- |
| `static` | `provider:<id>`, `mcp:<name>`, `service:<slug>` | A pasted API key, one secret header of an MCP server, or the key of a service |
| `static` | `oauth:<…>`, `resource:<…>` | A token that Druks minted, until it expires |
| `app_key` | `service:<slug>`, `mcp:<name>` | A GitHub App private key and webhook secret, or the OAuth client that an admin set for an MCP server |
| `oauth` | `service:<slug>`, `mcp:<name>` | A refresh token and the client that refreshes it |
| `subscription` | `provider:<id>` | The token payload of a provider subscription |
| `session` | `service:<slug>` | A linked WhatsApp or Twilio number and the secrets of its session |

A revoked row keeps its facts and loses its secrets. An agent call keeps its
reference to the row that it billed. A reconnect revives the row.

The secret `secrets_key` encrypts the vault, the browser states, and
the secret settings of apps with AES-256-GCM. Each database column supplies
authenticated associated data. Each value gets a derived encryption key. The
setting is one or more comma-separated, base64-encoded 32-byte master keys:

```bash
python3 -c 'import base64, os; print(base64.b64encode(os.urandom(32)).decode())'
```

The first key encrypts new values. Each listed key can decrypt values. To rotate
the key, put a new key first in `.env`. Then run `docker compose up -d`:

```bash
DRUKS_SECRETS_KEY=<new>,<old>
```

While a stored row depends on the old key, keep that key. If you lose each key
for a row, you cannot recover that secret. Reconnect the OAuth grants and the
subscriptions. Enter the static tokens again. Log in to the affected browser
sessions again. Validation and API errors do not include submitted secret
values.

`SECRETS_KEY` in `.env` encrypts the secret entries of each sandbox in the
Drukbox database. The installer generates it for the Drukbox API and the secrets
exchange. Rotate it as you rotate `secrets_key`, with the new key first.

GitHub App private keys, the operator identity's and the review identity's,
are encrypted vault rows.
