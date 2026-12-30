---
title: "Deploy Druks"
description: "Install, expose, upgrade, and roll back a production Druks stack."
sidebarTitle: "Deployment"
icon: "server"
---

`compose.yaml` holds the full stack. It includes Druks, Postgres, Redis,
Drukbox, its secrets exchange, the secrets proxy, the janitor, the SSH gateway,
and the Caddy edge. The `web` service contains the DBOS durable engine and
serves the dashboard SPA. The `drukbox` service is the sandbox control plane.
`install.sh` writes `COMPOSE_PROFILES` to `.env`. After that, `docker compose`
in the install directory starts the services of the selected shape.

A **local** install (`DRUKS_PROVIDER=docker`) enables `COMPOSE_PROFILES=proxy`.
`drukbox` mounts the Docker socket of the host. Sandboxes are sibling
containers on the host daemon. The dashboard is on `127.0.0.1:8001`, with no
Caddy. See [Full local](full-local.md).

A **remote** installation uses each other `DRUKS_PROVIDER` value. It enables
`COMPOSE_PROFILES=hosted,proxy`. The `hosted` profile includes a remote Drukbox
control plane and stock Caddy. Caddy supplies the
identity edge and proxy with a bind-mounted Caddyfile. The `proxy` profile
includes the secrets proxy.

The **docker-sbx** provider layers `compose.docker-sbx.yaml` and enables
`COMPOSE_PROFILES=hosted,gateway`. The overlay connects the Drukbox services to
the [Docker Sandboxes](https://docs.docker.com/ai/sandboxes/) daemon of the host
(microVM sandboxes). The gateway is the SSH path into them. This provider runs
no secrets proxy, because sbx swaps the placeholders itself.

Prepare the host first. Install `docker-sbx`. Put the service user in the `kvm` group. Run
`sbx login`. Then run `sbx daemon start -d --policy balanced`. The installer stops
with a clear message when the daemon socket is missing.

Before this layout, each shape had its own overlay file. Those files are
retired. `compose.local.yaml` is the base with no profiles.
`compose.remote.yaml` is the base with `COMPOSE_PROFILES=hosted`. Deployments
that fetch compose files by path must update to `compose.yaml` (and
`compose.docker-sbx.yaml` for that provider).

Drukbox keeps its own schema in a `drukbox` database in the same Postgres, so
there is no second datastore to run or back up separately.

The Druks services use the **host network** so they can connect to Postgres, Redis,
Drukbox, and provider-specific sandbox addresses from the host network
namespace. The exe.dev shape reaches VMs over the host tailnet. Other providers
can return SSH addresses that are directly reachable.
Redis listens on `127.0.0.1:6379`, so it does not answer from the network. For
Postgres, see [Databases and access to Postgres](#databases-and-access-to-postgres).

## Databases and access to Postgres

One Postgres holds three databases:

| Database | Holds |
| --- | --- |
| `druks` | The state of Druks and DBOS |
| `drukbox` | The state of Drukbox |
| `druks_apps` | The tables of the apps that run in [the app server](#the-app-server) |

`druks init-db` makes `druks_apps`, its tables, and the login `druks_apps_server`.
The login can read, add, change, and delete rows of `druks_apps`. It cannot
make a table or connect to another database of Druks. `web` sets its password at
each start. Druks derives the password from the first `secrets_key`.

`druks init-db` also makes the login `druks_apps_tables`, which owns the tables
of the apps. An app server writes the SQL that changes those tables, and Druks
runs that SQL with a connection of this login. The login is no superuser. It
cannot connect to another database of Druks. In `druks_apps` it can make tables,
and it can read and write the copies of accounts, sign-ins and files, as the app
server can. `web` sets its password at each start, as it does for
`druks_apps_server`.

The schema `druks_backup` of `druks_apps` holds
[the backups of the tables that an install changed](#restore-the-rows-of-a-table).
`druks init-db` makes it. Only `druks_apps_tables` makes and drops tables there,
and `druks_apps_server` cannot read them.

Postgres listens on port 5432 of `127.0.0.1`. With [an app
server](#the-app-server), it also listens on the address of the host on the
Docker network `bridge`, by default `172.17.0.1`. The file
`~/druks/postgres/pg_hba.conf` says who can connect. The installer writes it
again on each run:

- Each login can connect from the host itself, without a password.
- From the `bridge` network, only `druks_apps_server` can connect, only to
  `druks_apps`, and only with its password.
- Postgres refuses all other connections.

With an app server, a container on the `bridge` network, such as a sandbox of the
`docker` provider, can open a TCP connection to the port. It cannot log in.

`druks init-db` also removes the right of all logins to connect to `druks` and
`drukbox`. The owner of a database keeps its access. If you made a login of your
own, such as one for reports, permit it again:

```sql
GRANT CONNECT ON DATABASE druks TO <login>;
```

### A Postgres that Compose does not run

`druks init-db` needs a login that can make databases and logins. Without these
rights it makes no apps database, continues, and logs what is missing. Druks
operates without this database. To add it, run this SQL one time as an
administrator, then run the installer again:

```sql
ALTER ROLE <login of DRUKS_DATABASE_URL> CREATEDB CREATEROLE;
```

If a `druks_apps` database exists already, make the same login its owner.

When two installations share one server, give each its own
[`DRUKS_APPS_DATABASE_URL`](configuration.md#core-process-settings).

## The app server

Without an app server, `web` runs each app, and a new or changed manifest file
needs `druks init-db` and a restart. With an app server, Druks changes its apps
with no restart.

The app server is one container that Drukbox runs from the Druks image, with the
command `druks apps serve`. It runs the App files, the Workflow files, the Step
files and the Python apps that do not ship with Druks. `web` keeps the apps that
ship with Druks, the Service files, the Watcher files, each run, and each call
of a service. The app server holds no credential: it gets a placeholder for each
one, and the [secrets proxy](#the-secrets-exchange-and-the-secrets-proxy) puts
in the value.

An installation has an app server when
[`DRUKS_APP_SERVER_IMAGE`](configuration.md#core-process-settings) names the Druks
image. To turn it on, run the installer one time with `DRUKS_APP_SERVER=1`. Each
later run keeps it and moves the variable to the new image. The variable holds the
digest of the image, because a tag such as `latest` can name another image later.
When it changes, the next start of `web` starts a new app server. The app server
needs the secrets proxy, so the `docker-sbx` provider has none.

The installer does not turn the app server on by itself, because the app server
does not run [everything that `web` runs](#what-the-app-server-does-not-run).

Turn it on when no run of the apps that move is live. A Python run that `web`
started, and that is not finished, fails in the app server, because the app
server saves the steps of a run in another way. A retry of such a run starts
from the beginning, so it does each step again, also one that sent a message.

### Turn the app server off

1. Read what stays behind. The rows that the apps wrote since the first install are
   only in `druks_apps`, and nothing moves them back. `web` then reads the tables in
   `druks`, which are as they were at that install. A new row there can get an id
   that a row in `druks_apps` has. `web` also does not have the
   [Python packages](#install-a-python-package) of the app server, and does not
   start with an App file whose package is missing.
2. Wait until no run of the apps is live. A run that the app server started
   fails in `web`.
3. In `.env`, make `DRUKS_APP_SERVER_IMAGE` and `DRUKS_APPS_DATABASE_HOST`
   empty. Then make the tables of the App files fit in `druks`, and start `web`:

   ```bash
   docker compose run --rm web druks init-db
   docker compose up -d
   ```

4. The app server still runs. Delete it with the `host_id` in
   `<DRUKS_DATA_DIR>/app-server.json` and the `DRUKS_SANDBOX_SERVICE_TOKEN` in
   `.env`:

   ```bash
   curl -X DELETE http://127.0.0.1:8780/hosts/<host_id> \
     -H "Authorization: Bearer <token>"
   ```

### What the app server does not run

These features work only in `web`. An app that needs one of them needs an
installation with no app server.

A file that uses one of these installs, and only the feature is missing:

| Feature | What happens in the app server |
| --- | --- |
| A workflow whose `agent` reads an input or a field | The run fails with the reason. Give `agent` the slug of an agent. |
| `forEach` on a step that uses a Workflow file | The run fails with the reason. |
| A field or an input typed with a service that lists accounts, such as Facebook Pages | A page, a save and a step that read the accounts fail. Druks tries an event that fills it for a day, and then drops the event and tells the person. |
| The steps of a run as a status in its chat | The chat shows no status. The page of the run shows the steps. |
| The guests of a channel | A guest can use no action of the app. |
| `SubjectActivity` in the question of a run of a Python app | The block shows no lines. It shows them on a page. |

The `poll` of a Watcher file in the app server can call only the methods that
Druks defines on the client of a service. A method that the client has from a
library, such as `conversations_history` of Slack, fails the poll. So does
`follow_redirects`.

An app with Python code does not load with one of these, and the install says so:

- A `@task`.
- A workflow with `every` and a `dispatch()`.
- A secret setting of the app or of a workflow.
- A `@step`, or a `run()`, whose return type is missing or is not one that
  Pydantic reads.
- A route that is not an HTTP route, such as a WebSocket.

A run fails at an instruction with one of these, because only `web` has them: a
workspace class of its own, an `after_agent` hook, `allow_rig`, a browser session
that the app declares, or a `SandboxSecret`.

Python code in the app server reads no status of a run, no list of the accounts
or the sign-ins, and no content of a file. The error says what to use in place
of it.

### Install the folder

```bash
docker compose exec web druks apps install
```

The command installs `<DRUKS_DATA_DIR>/manifests/` as it is:

1. `web` checks every file of the folder. A refusal changes nothing.
2. `web` starts a new app server and sends it the files. The app server of
   before serves in that time. A refusal of the app server changes nothing.
3. `web` changes the tables in `druks_apps`, in one transaction. First
   [Squawk](https://squawkhq.com/docs/rules) examines each change of a table that
   exists, and [a finding refuses the install](#confirm-a-change-of-a-table).
   The app server of before serves while `web` adds a table or a column that
   takes an empty value. For each other change, the requests to the app server
   wait until step 4 ends. A refusal of the database changes nothing.
4. `web` moves to the new app server: its routes, its tools for agents, its
   schedules and its watchers follow the files. It cancels each live run of a
   workflow whose file changed. Each other run goes on in the new app server.
   When this step fails, `web` stays on the app server of before, and the change
   of step 3 is undone.
5. `web` deletes the app server of before, at most 30 seconds after the move. A
   step that still runs there starts again from its beginning in the new app
   server, as after a restart.

The command prints what it did, or the reason of the refusal. An install takes
about as long as the start of an app server. Installs run one at a time.

The first install of an app moves its tables and their rows from `druks` to
`druks_apps`. The tables in `druks` stay as they are, so they use the disk a
second time. With an app server, `druks init-db` changes only the tables of Druks
itself.

#### Confirm a change of a table

A new record, and a new field that can be empty and links nothing, need no
confirmation. These changes of a record that exists do:

- `key: true` comes or goes.
- A new field links a record, a person, a file or a sign-in.
- A field with `many: true` comes or goes.
- A column that Druks fills, such as `created_at`, comes back or is no longer
  needed.

The refusal has one line for each finding: the SQL, the name of the rule, and the
reason. To run the changes with their findings:

```bash
docker compose exec web druks apps install --confirm
```

#### Restore the rows of a table

Before each change other than a new table, or a new column that can be empty and
links nothing, `web` backs up the table to the schema `druks_backup`. The result
of the install names each backup in `table_backups`. The name is that of the table,
cut to 40 characters, and the UTC time. The comment of the backup has the whole
name of the table. `web` keeps the three newest backups of each table.

A migration of a Python app can change each table of the app, so `web` backs up all
of them before it.

A backup holds the rows of the table, and not its rules and links. Druks restores
nothing by itself. Read a backup, and write back what you need:

```bash
docker compose exec postgres psql -U druks -d druks_apps
```

```sql
\dt+ druks_backup.*
SELECT * FROM druks_backup.jotter_jot_20261229_104223_791780;
UPDATE jotter_jot SET title = backup.title
  FROM druks_backup.jotter_jot_20261229_104223_791780 AS backup
  WHERE backup.id = jotter_jot.id;
```

### Install a Python package

The `python` package of an
[App file](manifest-files.md#python-code-of-an-app-file) comes from a commit of a
Git repository. So does [a Python app](writing-an-app.md), which has an entry point
and no App file:

```bash
docker compose exec web druks apps install \
  --repository https://github.com/acme/acme-reports \
  --commit 5b1775a0c3f2d4e6a8b0c2d4e6f8a0b2c4d6e8f0
```

The commit is its full id. The root of the repository has the `pyproject.toml` of
the package. The same command with another commit installs another version. Put an
App file in the folder after the install of its package, then run `druks apps install`:
`web` does not start with an App file whose package is missing. `web` checks the files
of the folder after the app server built the package.

`web` fetches the source and runs none of its code. The new app server builds
the wheel and installs it together with the packages of the earlier installs.
`web` keeps each wheel in `<DRUKS_DATA_DIR>/apps-packages/`. A later app server
with the same packages and the same image of Druks installs the same wheels,
with no Git server and no package index.

For a private repository, give a token that can read it. Druks does not save it, so
give it again with the next commit:

```bash
docker compose exec -T web druks apps install \
  --repository https://github.com/acme/acme-reports \
  --commit 5b1775a0c3f2d4e6a8b0c2d4e6f8a0b2c4d6e8f0 \
  --token-stdin < token.txt
```

When a workflow of the app has a sandbox with its own setup, build it after the
install with `docker compose exec web druks sandboxes build`.

To remove a package, first remove the App file that names it, if it has one, and the
`[apps.<name>]` table of its app in `druks.toml`. Then:

```bash
docker compose exec web druks apps install --remove acme-reports
```

The rules for a package:

- All packages share one Python with Druks. A package that needs another version
  of a dependency of Druks, or of another package, is refused.
- Each dependency comes from PyPI as a wheel. The app server has no compiler,
  and it does not read `tool.uv.sources`.
- The wheels of all packages with their dependencies have at most 100 MB.

After an upgrade of Druks, and after an install or a removal of a package, the
new app server finds the dependencies of every package again, so a dependency
can get another version. This needs PyPI. When a package no longer fits, `web`
keeps the app server that runs. After an upgrade, its log has the reason.

#### Runs that go on in a new version

A run of Python code goes on in the new app server, with the new code. The steps
that it finished keep their results. The result of the install lists in
`waiting_runs` each run that waits for an answer, of each app whose commit
changed or that is gone, with one of these notes:

- "The run goes on with the new code after the answer."
- "The new version has no such workflow, so the run cannot go on. Cancel it."

A person who answers a question from before the install reads "The app changed since
this question." The line is in the Inbox, on the page of the question, in the message
in Slack or Teams, and in what `get_gate` returns. An agent that asked the person in
its own words tells them. Druks refuses an answer on the dashboard, in a message or
from an agent when the person or the agent did not get the line yet, and says to read
the question again. The next answer goes in. A new build
of the same commit, as after an upgrade of Druks, adds no line.

When the new code does not fit what a run recorded, the run fails. See
[A run fails because the code of its workflow changed](troubleshooting.md#a-run-fails-because-the-code-of-its-workflow-changed).

#### The tables of a Python app

A Python app brings its tables as
[migrations](writing-an-app.md#models-and-migrations). The new app server writes
the migrations that did not run yet as SQL, and `web` runs that SQL in the
transaction of the other changes. Squawk examines each migration of tables that
`druks_apps` has, and [a finding refuses the
install](#confirm-a-change-of-a-table).

**Druks trusts this SQL.** It runs with the login `druks_apps_tables`, which owns the
tables of every app of the app server. Squawk looks for changes that block or
break a table, and not for harmful SQL. A migration can thus read, change and
delete the rows of another app. It cannot open the core database `druks`. The
first install of an app copies from there only the tables whose names start with
the name of the app, and refuses a migration that makes another table. Read the
migrations of a commit before you install it.

- A migration cannot read rows with Python, for example with `op.get_bind()`.
  The app server has no rights to change a table, so it only writes SQL. Use the
  operations of Alembic, or SQL in `op.execute()`. For the same reason, no
  migration can rename a table or a column with encrypted values.
- A colon before a word in `op.execute()` names a value. Write `\\:` for a colon of
  the text, as in `'{"is_open"\\:true}'`. The install refuses a name with no value.
- Alembic writes a tab in the values of a migration as four spaces.
- `COMMIT` in a migration does nothing. The install is one transaction.
- The first install cannot move two tables that link each other, unless the links are
  `DEFERRABLE INITIALLY DEFERRED`.
- A commit needs the revision that the tables are at. An older commit without that
  revision is refused.
- A table can link the accounts, the sign-ins and the files of Druks, and the tables of
  the app. The apps database has no other table of Druks.
- `--remove` keeps the tables of the app and their rows. A later install of the app
  uses them again.

### A change on the Workflows page

With an app server, **Save** and **Delete** in
[Studio](manifest-files.md#install-an-app-file) run the same install for an
admin. `web` writes the change to the folder and installs the folder as it is. So
the install also takes each other file that someone changed on the server, and
the page names those files first. When the install refuses, `web` puts the file
back as it was, and the page shows the reason.

Two things differ from the command:

- The page confirms no [change of a table](#confirm-a-change-of-a-table). The
  page changes no App file, so a finding comes from an App file that someone
  changed on the server. Run `druks apps install --confirm` then.
- An app that did not load in the app server of before does not refuse the
  install, because no change on the page repairs it. An app that loaded before
  and does not load now refuses it.

When no install can pass, because another file of the folder is not valid, a
delete of a file that is not valid only removes the file. The next install
takes the folder without it.

### At a start of `web`

`web` asks the app server what it runs, and uses it when the app server serves
the files of the folder in the version of `web`. Else `web` starts a new app
server right after its own start: when no app server exists yet, when the app
server is gone, when a file of the folder or [the apps that `druks.toml` turns
off](configuration.md#disabled-apps-and-services) changed while `web` was down,
when Druks has a new version, and when the first `secrets_key` changed.

A start confirms no [change of a table](#confirm-a-change-of-a-table). When Squawk
finds a risk, `web` keeps the app server that runs, with the files of before.
With no app server that runs, the apps of the app server do not run until
`druks apps install --confirm`.

Until the app server is connected, `web` does not know the apps of the app
server. A request to one of them, and to a run of one of them, gets a `503` with
"Druks is starting its apps. Try again in a moment." A run that wakes in that
time waits for the app server, for up to ten minutes. So does the tick of a
schedule. A timer, and a start or an answer that an app saved, wait until the
app server is connected.

### What the app server runs as

Drukbox starts the app server as `root`, because the image installs the
certificate of the secrets proxy at its start. The code of the apps runs as that
user, in the container. `web` runs as the deploy user.

## First-time setup on a fresh box

Prerequisites: Docker with the Compose plugin. Druks supports Postgres 16 and
newer. `compose.yaml` runs Postgres 16. The exe.dev shape also
needs `tailscaled` joined to the intended tailnet (`tailscale status` shows
peers). Other remote providers have their own network and credential
requirements.

For the local Docker shape, see [Full local](full-local.md).

The image registry provides Druks service and sandbox images for both
`linux/amd64` and `linux/arm64`.

`install.sh` handles everything else. This work includes `compose.yaml`, the
Caddyfile, `druks.toml`, the rendered `.env`, image pulls, and DB initialization.

### 1. Run the installer

```bash
curl -fsSL https://druks.ai/install.sh | DRUKS_PROVIDER=exe bash
```

`docker` is the default provider for the local shape. A remote deployment names
its provider. Use `exe` for exe.dev. Use another Drukbox provider name for the
generic remote shape. The first pass writes `~/druks/druks.toml`.

It creates `~/druks/.env` with generated secrets, and exits if required values
are missing. The output identifies each missing value. Edit `druks.toml`, and
add each missing secret to the
[secrets section](configuration.md#secrets-of-an-installation) of `.env`. For a
generic remote shape, fill `[sandbox.<provider>]` from the Drukbox
[configuration reference](https://github.com/getdruks/drukbox).
The installer also creates `paths.harness_config_root`. Put optional CLI
configuration in the harness directory under that root.

After boot, connect the GitHub App that Druks uses from **Settings → Connections**.
Use the permission table in [Configuration](configuration.md#github).

The sandbox backend defaults to the local `docker` shape. On the first run, set
`DRUKS_PROVIDER` to select another shape. Use `exe` for exe.dev with Tailscale.
Use another Drukbox provider name for the generic remote shape. Druks passes this
name through without a provider registry.

Later runs read `[sandbox].provider`
from `druks.toml`. Thus, the environment flag only seeds a new installation.

If you want another installation directory, set
`DRUKS_INSTALL_DIR=/srv/druks`.

To install the deploy files of one commit, push it and set `DRUKS_REF` to its
full SHA. If the commit is in a fork, also set `DRUKS_REPO` to that repository,
as `<owner>/<name>`. To run a backend image that you built, tag it
`ghcr.io/getdruks/druks:<tag>`, set `DRUKS_TAG` to that tag, and set
`DRUKS_SKIP_PULL=1`. The installer then skips the pull of the backend image
and `docker compose pull`. Compose still pulls each image that is missing. From a
checkout of the commit:

```bash
docker build -t ghcr.io/getdruks/druks:dev .
DRUKS_REF="$(git rev-parse HEAD)" DRUKS_TAG=dev DRUKS_SKIP_PULL=1 bash scripts/install.sh
```

### 2. Re-run the installer

```bash
curl -fsSL https://druks.ai/install.sh | bash
```

The second pass creates `.env` from `druks.toml` and validates the required
values. Then it runs `docker compose pull`. It migrates the databases with
`docker compose run --rm web druks init-db`. A remote installation also migrates
the Drukbox schema. Then it runs `docker compose up -d`, restarts `web` so that
it reads `druks.toml` again, builds the sandbox images, and runs `druks doctor`.
Startup does not run migrations.

### 3. Make sure that the stack operates

```bash
cd ~/druks
docker compose ps
curl -fsS http://127.0.0.1:8001/health
```

The installer built the sandbox images. Then connect the providers for your
selected harnesses from **Settings → Providers**. Use a subscription or API
key, as each provider supports. A subscription connection opens the provider authorization page.
Paste the returned code into the card. Credentials live in the database, not
in a host CLI login. Agent runs do not start when the selected harness has no
connected provider.

After you connect the required providers:

```bash
docker compose exec web druks doctor
```

Each configured check must pass. You can run the command before you connect the
harnesses. In that state, each disconnected harness reports a credential error.

### 4. Expose the public surfaces

**On exe.dev**, one port-share carries both dashboard and webhooks:

```bash
ssh exe.dev share port druks 8000
ssh exe.dev share set-public druks
```

The public provider webhooks use
`https://<host>/_external/{github,linear,jira}/events/`. The PAT-authenticated MCP
endpoint uses `https://<host>/mcp`. See
[Connect your agent](connect-your-agent.md). The dashboard uses
`https://<host>/`. exe.dev authenticates at the edge. Druks maps the asserted
email to your account.

**On another remote provider**, the dashboard uses your identity proxy. Set
`[identity].header` in `druks.toml` to the injected header. Webhook senders
cannot authenticate through SSO. They require a separate public HTTPS path.
The stack Caddy provides this path:

The proxy must strip any client-supplied copy of that identity header before
inserting its authenticated value. It must also terminate TLS and set HSTS.
Druks' shipped Caddy dashboard listener is loopback HTTP behind that edge.

Configure public webhook access:

1. Point an A record, such as `druks.example.com`, at the host.
2. Open inbound ports 80 and 443.
3. Set `[urls].webhook_host = "druks.example.com"` in `druks.toml`.
4. Run the installer again.

Caddy provisions a Let's Encrypt certificate for that hostname. It serves only
`GET` and `POST /_external/*`, agents' pictures at `GET /media/*`, the PAT-authenticated
`/mcp` endpoint, and the call streams at `/_calls/*`. It does not serve dashboard
routes or the identity header. Thus, a public client cannot forge the SSO gate.

Webhook URLs become
`https://druks.example.com/_external/<provider>/events/`. Agents connect at
`https://druks.example.com/mcp`
([Connect your agent](connect-your-agent.md)).

### External public ingress

If another proxy owns public ports 80 and 443, set `[urls].webhook_host` to
that proxy's public hostname. Druks uses this value for webhook and MCP URLs.
The setup command also writes it to the generated Caddy environment.

Keep the bundled Caddy's public listener on loopback with a service override:

```yaml
services:
  caddy:
    environment:
      DRUKS_WEBHOOK_HOST: "http://127.0.0.1:8081"
      DRUKS_WEBHOOK_BIND_HOST: "127.0.0.1"
```

Include this override after the shipped Compose files on every Compose command.
Do not erase the application hostname or edit the generated `.env` value.
The application and Caddy require different values for this deployment shape.

The external proxy must route `/mcp` to the Druks web listener without SSO.
It must preserve the bearer header and strip the trusted identity header.
The MCP route authenticates its own bearer. With the calls server on, it must
also route `/_calls/*` to `127.0.0.1:8002` with the WebSocket upgrade. The
dashboard routes remain behind the identity edge.

## The calls server

The calls server carries phone calls. Twilio streams a call's audio to it, and
it holds the call with the Voice card's model. Most installs do not need it, so
it is not in the default stack. To run it, add this service to
`compose.override.yaml`, and then run `docker compose up -d`:

```yaml
services:
  calls:
    image: ghcr.io/getdruks/druks-calls:latest
    restart: unless-stopped
    network_mode: host
    environment:
      DRUKS_URL: http://127.0.0.1:${DRUKS_WEB_PORT:-8001}
```

It listens on `127.0.0.1`, on the port in `PORT`, else `8002`. `DRUKS_URL` is
the address where it reaches Druks. Without `DRUKS_URL`, it reads the Druks
address of each call from the `X-Druks-Url` header of the stream, and refuses a
stream without one. The proxy in front then sets `X-Druks-Url` itself and never
passes a caller's value. It keeps no files and no keys: Druks gives it what each
call needs when the call starts. That includes the `/mcp` address:
`urls.mcp_url`, else `/mcp` on the webhook address. The calls server must reach
that address.

Caddy passes `/_calls/*` to the calls server, on the webhook host and on the
`:8000` listener, with the WebSocket upgrade. The call token in the path
authenticates each stream.

The image changes only when the calls server changes. A Druks upgrade therefore
restarts it, and ends its live calls, only when a new calls image exists.

## The secrets exchange and the secrets proxy

A sandbox holds a placeholder for each credential, never the value. Two
Drukbox services put the value into the request:

- `drukbox-exchange` runs `python -m secrets_exchange` from the Drukbox image
  on every shape. It keeps each issuer value in memory. It binds
  `127.0.0.1:8781`, so only the proxy and the Drukbox API reach it.
- `drukbox-proxy` runs `ghcr.io/getdruks/drukbox/proxy` under the `proxy`
  profile. A sandbox sends its HTTPS through it. The proxy swaps the
  placeholder for the value. It binds port 8880 at the host of
  `[sandbox].proxy_url` and no other address. A proxy on a public address
  accepts requests from anyone.

`[sandbox].proxy_url` is the address a sandbox dials. The docker shape sets
the gateway of Docker's `bridge` network, by default `http://172.17.0.1:8880`.
A remote shape sets the address of the Druks host that its sandboxes reach. On
exe that is the tailnet address of the Druks box, and the tailnet policy needs
one grant from `tag:sandbox` to that box on `tcp:8880`. The proxy is the only
connection from a sandbox to the Druks host. docker-sbx runs no proxy and
leaves the value empty.

The proxy writes its CA into the `secrets_proxy_ca` volume at its first start.
The Drukbox API mounts the volume read-only and reads the public certificate
at `SECRETS_PROXY_CA_FILE`. Only the proxy user can read the key file. A
sandbox with secrets installs the certificate at boot and trusts the proxy for
the hosts with a registered secret. [The app server](#the-app-server) installs it
too. No other service in the deployment uses that CA.
The exchange fetches an issuer value from the Druks web process at
`[sandbox].issuer_url`, `http://127.0.0.1:8001` on every shape, over plain
HTTP on the host loopback. The API and the exchange trust no extra CA. A
Drukbox on another server reaches the issuer route through
[the issuer listener](#the-issuer-listener).

A subscription token is such a value. The issuer route is
`GET /api/secrets/<identity id>/<name>`. It authenticates the sandbox's
identity bearer and nothing else, and it answers `value` and the provider's
`expires_at`. When a stored credential changes, Druks orders a refresh through
the Drukbox API at `POST /hosts/<host id>/secrets/<service>/refresh`, one
request for each live sandbox that holds it.
[Concepts](concepts.md#instructions-harnesses-workspaces-and-sandboxes) names
the changes. Druks never connects to the exchange.

An identity dies with its sandbox. Druks revokes it before it deletes the
sandbox, and the issuer denies a terminal run's identity before any cleanup.
A run that dies without its cleanup leaves its sandbox until the lease ends.
The `release_orphan_boxes` task runs every hour and releases such a sandbox
sooner. Drukbox reaps a sandbox at the end of its lease in any case. The
Drukbox doctor checks the exchange, and `druks doctor` shows that result in
its `drukbox` check.

The proxy also serves two paths of Druks itself, at names that no DNS answers.
`SECRETS_PROXY_ROUTES` in `deploy/compose.yaml` names them:

- `https://druks.internal/mcp` is the MCP server, for a sandbox.
- `https://apps.druks.internal/api/app-server/secrets` is for the app server,
  which asks one time, at its start. It authenticates the bearer of the app
  server and nothing else. It answers the secret that signs the messages between
  Druks and that app server, the URL of the apps database with the login of the
  app server, and the key of the encrypted columns of apps. Druks derives each
  secret from `secrets_key` and stores none.

Drukbox encrypts the secret entries of each sandbox with `SECRETS_KEY`. The
installer generates `SECRETS_KEY` in `.env` for the API and the exchange.

An install from before these services has `SECRETS_KEY` in `[env]` or in
`[sandbox.<provider>]`. Move that value to the `SECRETS_KEY` line in the secrets
section of `.env`, set `[sandbox].proxy_url`, and run the installer again.

`deploy/compose.yaml` pins the Drukbox service image and the proxy image to one
Drukbox build. To run another build, set `DRUKS_SANDBOX_SERVICE_IMAGE` and
`DRUKS_SECRETS_PROXY_IMAGE` in `[env]`. Give both the same tag.

### The issuer listener

A Drukbox on another server fetches each value from the Druks instance that
owns it, at the issuer URL on the secret. The web process binds loopback, so
Caddy serves the issuer route at a configured address:

1. Set `[sandbox].issuer_url` to the address of the Druks host that Drukbox
   reaches, for example `http://100.64.0.5:8001` on the tailnet.
2. Run the installer again.

The installer renders `DRUKS_ISSUER_HOST` and `DRUKS_ISSUER_BIND_HOST` from
that value. Caddy binds that address and serves only `GET /api/secrets/*`. It
answers 404 for every other path. The route authenticates the sandbox's
identity bearer. Nothing served there resolves the identity header. On the
tailnet, the policy needs one grant from the Drukbox host to the Druks host on
that port. The listener is plain HTTP. Give it an address that only the
tailnet or a private network reaches. Leave `[sandbox].issuer_url` empty for a
local Drukbox: the exchange reaches web on loopback.

## Update and redeploy

Edit `druks.toml`. Then run the installer from the version that you will deploy.
The installer creates `.env` and refreshes `compose.yaml`, the Caddyfile, and
`postgres/pg_hba.conf`. It
applies new migrations with `docker compose run --rm web druks init-db`. A remote
installation also migrates Drukbox.

Then the installer pulls the images, starts the stack, builds the sandbox
images, and runs `druks doctor`. Compose replaces only changed services. To
migrate without the installer, run `docker compose run --rm web druks init-db`.

A new or changed App file in `<DRUKS_DATA_DIR>/manifests/` needs
`docker compose run --rm web druks init-db`, then `docker compose restart web`.
Until `druks init-db` has run for the new or changed file, `web` does not start.
See [Install an App file](manifest-files.md#install-an-app-file). An installation
with [the app server](#the-app-server) runs `druks apps install` in place of both.

After a deploy without the installer, such as a rollback, build the sandbox
images:

```bash
docker compose exec web druks sandboxes build
```

The command asks Drukbox to prepare each declared sandbox on the provider of its
[machine](configuration.md#machines). It always includes Chat, the browser, and
the template of the agent toolchain alone, `druks.workflows:toolchain`, which
every workflow without a sandbox shares. The builds run at the same time. The
command prints the label and the provider of each template. To build only some
templates, give their labels:
`druks sandboxes build druks.chat.bridge:sandboxes/chat.sh`.
Drukbox pulls the base image and reuses a template only when its digest and
setup script match. A changed digest starts a new template build. Docker
Sandboxes also loads the refreshed base image into its separate image store.
Older templates follow Drukbox's unused-template cleanup policy. Existing
hosts keep their image until they are released.

The command waits for each template build, which can take several minutes,
and fails with the build error from Drukbox when a build fails. A failed image
pull or store load also fails the command. While it waits, the command prints
each new step of the build, such as the last line of the setup script's output,
with the seconds since it began waiting. A failed build names the step it failed
in.
`druks doctor` reports a template that is still building as pending; runs wait
for it. Druks waits up to an hour for the base image download and store load.

Recreating `web` interrupts in-flight execution. DBOS recovers compatible
workflows from completed checkpoints when the process returns. Changes to
workflow structure, step order, step names, or serialized input can break
compatibility.

Before such a deployment, drain affected runs. You can also keep
an executor with compatible code until the runs finish. Recovery does not
preserve a live agent process inside a sandbox. It follows the operation
boundary in
[Concepts](concepts.md#durability-and-recovery).

### One-time: upgrading a box that ran the backend as root

The backend containers use the deployment user (`DRUKS_UID` and `DRUKS_GID`),
not root. A host from an older deployment can have root-owned files. The
non-root containers must write to `logs/` and `prompt-cache/` in the data
directory.

`install.sh` sets `DRUKS_UID` and `DRUKS_GID`. It also changes the
owner of the sandbox-keys volume. The script does not have root privileges. If
the host has root-owned files, run this command one time. If you changed
`DRUKS_DATA_HOST_DIR`, adjust the path:

```bash
docker run --rm -v "$HOME/druks-data:/d" alpine chown -R "$(id -u):$(id -g)" /d
```

The root container changes the owner of the bind-mounted host paths. The host
does not require `sudo`. Then run the normal upgrade with `install.sh`. It writes
`DRUKS_UID` and `DRUKS_GID`. It changes the owner of the sandbox-keys volume and
recreates the stack as the deployment user.

A new installation does not require
this step. `install.sh` and the deployment user own its files from the start.

### Channels

| Channel | What the installer installs |
| --- | --- |
| `stable` | The latest release. A new installation uses this channel |
| `main` | The newest build of `main`, the development version. It can break |

Set `DRUKS_CHANNEL` to select the channel. Later runs keep it:

```bash
curl -fsSL https://druks.ai/install.sh | DRUKS_CHANNEL=main bash
```

On `stable`, the backend image and the deploy files come from one release. With a
release after v0.16.0, so does the Druks sandbox image of the `docker` provider.

If you move from `main` to `stable`, the release can be older than your database
schema. The installer then stops when it migrates the database, before it
starts the older version. `.env` and `compose.yaml` then name the release, so do
not run `docker compose up`. To go back, run the installer with
`DRUKS_CHANNEL=main`. Move to `stable` after a release that is newer than your
installation.

To install one exact version, set `DRUKS_REF` to its tag or full SHA. See
[Releasing Druks](releasing.md#install-an-immutable-version). The next run
without `DRUKS_REF` goes back to the channel.

## Rollback

Each Druks commit has an image tag in the form `:sha-<full-git-sha>`. The image
contains both the API and the SPA build. It is one release artifact.
Pin a specific build by setting `DRUKS_TAG` in `.env`:

```bash
DRUKS_TAG=sha-0123456789abcdef0123456789abcdef01234567 docker compose up -d
docker compose exec web druks sandboxes build
```

With [the app server](#the-app-server), first set `DRUKS_APP_SERVER_IMAGE` in
`.env` to the same image, here
`ghcr.io/getdruks/druks:sha-0123456789abcdef0123456789abcdef01234567`. If you do
not, the app server keeps the newer image. The next run of the installer sets
the variable again.

If you roll back to a release, also set `DRUKS_SANDBOX_TAG` to its tag. It selects
the Druks sandbox image.

These commands roll back the image, not the database schema. `druks init-db`
only upgrades migrations. It does not downgrade them. Before you select an
older image, make sure that its code can read the current schema. Make sure that
it can read the current `druks.toml` and `.env`. Active workflows must also be
compatible with that code.

## Logs / stop

```bash
docker compose logs -f web
docker compose logs -f drukbox               # the sandbox control plane
docker compose down
```

## Usage

`druks usage` prints, as one JSON object, what the installation used on each
UTC day from `--since` through `--until`. Without `--until`, or with a later day,
it ends at today:

```bash
docker compose exec -T web druks usage --since 2026-12-01 --until 2026-12-24
```

Each day holds the minutes of the sandbox boxes by provider and machine, and the
agent calls and chat turns of each harness and model, with their cost and tokens.
`machine` is empty for a box at the default size of its provider, such as a
browser box. `harness` and `model` can be null. A call, a turn and a box count on
the day they ended, so a box that still runs is not in the totals. A chat turn
that Druks lost has no end, so it is never counted. `count` includes the
`abandoned` calls: their run ended first, or Druks ran their step again.
`costUsd` is a decimal string at API prices, also when a subscription pays for
the call. It holds only the costs that Druks stored. `costUnknown` counts the
calls with no stored cost, such as an abandoned call. A harness that reports a
cost of 0 for a model with no price counts as 0. `input` includes the cached
input and the cache creation, and `output` includes the reasoning. Drukbox keeps
a deleted box for 30 days by default, so an older day has no sandbox minutes.

The command exits with an error when `--until` comes before `--since`, and when
Drukbox does not list the boxes: when it does not run, when its build is too old
to list deleted boxes, or when it refuses the sandbox service token. An admin
gets the same answer from
`GET /api/usage/installation?since=2026-12-01&until=2026-12-24`.

## How the proxy routes

exe.dev exposes one port. Caddy enforces access for each path. It uses the stock
image, host network, port `:8000`, and the Caddyfile from the installer:

- **Webhooks:** Druks exposes `GET` and `POST /_external/*` publicly. The matching webhook
  class authenticates each request. Per-provider paths land under
  `/_external/<provider>/<category>/`. App role-module discovery
  registers them at import time. `GET /_external/files/<file-id>` serves a
  file only to a [link that Druks signed](files.md#give-a-provider-a-link-to-a-file).
- **Agent pictures:** Druks serves an agent's picture at
  `GET /media/<file-id>` with no sign-in, because a channel's servers fetch it.
  Any other file id answers 404.
- **MCP:** Druks exposes `/mcp` publicly. A personal access token authenticates
  each request inside Druks. Caddy does not buffer this route, so its SSE frames stream.
- **Calls:** Druks exposes `/_calls/*` publicly. Twilio streams a call's audio
  there, and Caddy proxies it to the calls server on `127.0.0.1:8002`. The
  calls server asks Druks to check the call token in the path.
- **Dashboard:** Everything else requires a nonempty trusted identity header. The exe.dev
  login supplies this header. Caddy proxies the request to `web` at
  `127.0.0.1:8001`. This service supplies the API, SPA, and app frontends. Druks
  maps the asserted email to your account for each request
  ([access control](configuration.md#public-urls-and-access-control)).
