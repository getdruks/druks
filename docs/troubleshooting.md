---
title: "Troubleshooting"
description: "Diagnose startup, access, webhook, harness, sandbox, gate, recovery, and app-loading failures."
icon: "life-buoy"
---

Start with the non-mutating diagnostics:

```bash
cd ~/druks
docker compose ps
docker compose exec web druks doctor
docker compose logs --tail=200 web
```

`druks doctor` examines the full platform. It covers settings, secrets, service
credentials, data-directory writes, Postgres, migration heads, Redis, Drukbox,
harnesses, app imports, capability modules, and app-owned checks. A failed check
exits with a nonzero status.

If the normal Drukbox check passes but real execution fails, use the opt-in
sandbox check:

```bash
docker compose exec web druks doctor --sandbox
```

It provisions, connects to, reattaches to, and releases a real host. It consumes
provider capacity and can take about a VM minute.

## The stack does not start

### `load_settings` fails

Read the named field in the error. Common causes:

- **Secrets key:** `DRUKS_SECRETS_KEY` is empty, has invalid base64, or does not decode to 32 bytes.
- **A secret in `druks.toml`:** the error names the key. Run the installer again, and it moves the value to `.env`.
- A `druks.toml` value creates an invalid process setting.

Re-running `install.sh` renders `.env` from `druks.toml` and prints remaining
prerequisites. It does not replace a nonblank invalid value. Fix that value in
`~/druks/druks.toml`. Then run the installer again.

### Postgres or Redis is unreachable

```bash
docker compose ps postgres redis
docker compose logs --tail=200 postgres redis
docker compose exec web druks doctor
```

Druks and DBOS use Postgres for durable state. Do not delete the Postgres volume
as a recovery step. Redis holds transient coordination, but losing it can drop
in-flight webhook claims, OAuth state/cache entries, and provisioning-gate
state.

When the log of Postgres says `could not open file "/etc/postgresql/pg_hba.conf"`
or `could not load /etc/postgresql/pg_hba.conf`, the file with its
[access rules](deployment.md#databases-and-access-to-postgres) is missing, or
Postgres cannot read it. Run the installer again. It writes the file and its
permissions.

### A migration is missing

The web service never migrates on boot. Apply both the Druks and the Drukbox
migrations before starting the new images:

```bash
docker compose run --rm web druks init-db
docker compose run --rm drukbox .venv/bin/alembic upgrade head
docker compose up -d
```

The installer runs the same commands in this order.

`druks doctor` compares the database with the migrations of the image. The
`migrations` check covers the migrations of Druks. An `<app>:migrations` check
covers the migrations that one installed app ships. A check fails when the
database is behind the image or has no migrations. Run `druks init-db` as shown
above. When the database has a revision that the image does not know, the check
passes and names the revision. A [rollback](deployment.md#rollback) to an older
image leaves the database in this state.

The `app_server:migrations` check covers the database for the app server.
`no apps database` is not a failure for an installation without [the app
server](deployment.md#the-app-server). See [A Postgres that Compose does not
run](deployment.md#a-postgres-that-compose-does-not-run).

The check `app_server` fails with `does not answer` when no app server runs. The
report then lacks the apps of the app server. See [The app
server](#the-app-server).

### The tables of an App file do not match the file

This section is for an installation with no
[app server](deployment.md#the-app-server). With an app server,
`druks apps install` changes the tables.

`web` compares the tables of each enabled App file with the file when it
starts, and changes no table. When they differ, `web` does not start:

```text
The tables of the App file 'peer_tracker' do not match the file. `druks init-db` would add the column 'notes' to the table 'peer_tracker_peer'. To start Druks without the app, set `enabled = false` under `[apps.peer_tracker]` in druks.toml.
Run `druks init-db`, then start Druks again.
```

The message has one line for each App file that differs, with each difference.
A new or changed App file needs `druks init-db` before `web` starts:

```bash
docker compose run --rm web druks init-db
docker compose restart web
```

When `druks init-db` refuses the change, such as a field whose type changed,
the line is the refusal of `druks init-db`. Do what it says, then run
`druks init-db` again. See
[Install an App file](manifest-files.md#install-an-app-file).

To start Druks first and correct the file later, turn that app off in
`druks.toml` and restart `web`. Druks then does not compare its tables. See
[Disabled apps and services](configuration.md#disabled-apps-and-services).

## The dashboard is inaccessible

The edge authenticates the request. Druks maps its asserted identity to an account.
Distinguish the failure by what you see:

- If the browser redirects to `__exe.dev/login`, sign in at the edge.
- If the browser shows "couldn't resolve your identity," examine the configured
  identity header. Make sure that the proxy sends exactly one nonblank value.
- If the browser shows "Assertion rejected: …," use the error class to select
  the configuration. For signature or key errors, examine `identity.jwks_url`.
  For issuer or audience errors, examine the related claim setting. For expiry
  errors, compare the clocks of the edge and host.
- If Druks opens on the Set up Druks conversation, it resolved your account.
  Connect a model under **Settings → Providers**.
- If `none` mode returns 503, remove extra accounts or switch to `header` mode.
- If a run refuses to start, connect its selected harness.

Redis loss does not sign browsers out — there are no sessions. It only drops
in-flight connect attempts and other transient coordination.

Examine the identity configuration:

```bash
sed -n '/^\[identity\]/,/^\[/p' ~/druks/druks.toml | grep '^mode ='
grep -E '^(DRUKS_AUTH_HEADER|DRUKS_UPSTREAM)=' ~/druks/.env
docker compose logs --tail=200 caddy web
```

The local `docker` shape does not use Caddy. Use
[http://127.0.0.1:8001](http://127.0.0.1:8001). It runs with
`[identity].mode = "none"` — no authentication —
and must remain loopback-only.

## Webhooks are not arriving

Examine the webhook path:

1. Run `druks doctor`.
2. If `webhook_ingress` fails, fix DNS, TLS, or edge routing before you examine the provider.
3. Make sure that the provider URL is
   `https://<host>/_external/<provider>/events/`.
4. Make sure that its webhook secret matches the service configuration in
   **Settings → Connections**. For 24 hours, the card of the service shows
   when Druks last refused a request because it could not verify the sender.
5. Examine the provider delivery log and `docker compose logs web`.

When you set `urls.webhook_host`, the doctor sends an unsigned GitHub probe and
expects HTTP 401 from Druks. A different response means the request did not
arrive at the webhook verifier.

Druks deduplicates webhook delivery in Redis. A handler failure releases the claim
and returns an error so the provider can redeliver. App subscribers must
be idempotent.

## Slack sends many events that start nothing

Slack sends the bot every message of each channel that the bot is in, tagged or
not. Druks ignores most of them, such as an untagged message or an edit. For most
ignored messages, the log has one info line with the channel id and the reason.
The line does not have the text of the message. To count the lines by channel,
run:

```bash
docker compose logs web | grep -o "ignores a message in Slack channel [A-Z0-9]*" | sort | uniq -c | sort -rn
```

Slack opens a channel by its id. If the bot is not needed in a noisy channel,
remove it from that channel.

## An agent cannot connect to `/mcp`

Examine the MCP path:

1. If the endpoint returns 401, mint a new token in **Settings → API tokens**.
2. Send the token as `Authorization: Bearer <token>`.
3. If the edge redirects or returns 404, run the installer again.
4. As an alternative, copy `deploy/caddy/Caddyfile`.
5. Then run `docker compose up -d caddy`.
6. Make sure that the backend answers directly:
   `curl -X POST http://127.0.0.1:8001/mcp` returns 401, never 404.

If the backend answers but an agent in a sandbox has no Druks tools, run
`docker compose exec web druks doctor --sandbox`. Its `sandbox_mcp` check calls
`/mcp` from a sandbox at the address that the sandbox gets. A `CONNECT tunnel
failed, response 403` means that the secrets proxy refused the address. See
[`urls.mcp_url`](configuration.md#public-urls-and-access-control) for the
addresses that a sandbox reaches.

### An agent does not find a chat, a reminder, or a schedule

An agent finds only the chats of its own sandbox. See
[Talk to an agent](chat.md#talk-to-an-agent). A tool call that names a chat, a
reminder, or a schedule of another agent answers that it was not found. A schedule's
call follows the same rule. Ask the agent of that chat, or use a token from
**Settings → API tokens**, which acts in every chat of its person.

## An agent run will not start

### Harness not connected or expired

Open **Settings → Providers** and reconnect the Anthropic or OpenAI
subscription, or add the API key, that the model's provider needs. Host CLI
logins do not count. Druks validates the database credential before
provisioning a sandbox.

### Model has no harness

A model id is `provider/model`, such as `anthropic/claude-opus-4-7`. A bare id
names no harness. Clear a stale per-instruction override on the app's settings
page or pick a model from the picker.
Druks does not silently route an unknown model to another CLI.

### Drukbox is unreachable

Run:

```bash
docker compose exec web druks doctor
docker compose logs --tail=200 drukbox
```

Make sure that the service listens at `[sandbox].service_url` in `druks.toml`.
For remote providers, a healthy Drukbox API does not prove SSH access. Then
follow with `druks doctor --sandbox`.

### The secrets exchange is unreachable

`druks doctor` reports the `drukbox` check as `exchange:` with the fix from
the Drukbox doctor. On the Druks stack, run:

```bash
docker compose up -d drukbox-exchange
docker compose logs --tail=200 drukbox-exchange
```

The exchange binds `127.0.0.1:8781` on the Druks host. Until it answers, a
sandbox gets no value for its placeholders, and each agent call fails at the
provider with an authentication error.

### A sandbox process appears stuck

Druks copies the dashboard transcript from files that a detached VM process writes.
Druks polls over SSH and retries transient reconnects for up to five
minutes. Examine the agent call transcript and stderr first. Then examine the web and
Drukbox logs. A worker restart does not guarantee attachment to the same live
agent process. Recovery follows the durable operation boundary.

## A Chat message failed

Druks tries a delivery up to five times. If every attempt fails, the message
shows **Failed**, and Druks replies in a connected channel that it failed.

## A run waits

`parked` means that DBOS suspended the workflow on a gate. The workflow did not stall.
Open the subject detail page to see its current ask. In-app review offers
approve, request changes, or cancel. The owner system answers an external gate.

If no notification arrived:

- A run that a chat started asks in that chat. Any other run sends its notification to
  the run's account. A question that names an
  [approver](writing-an-app.md#wait-for-input) sends its notification to the
  approver instead, also when another account's chat started the run. See
  [Notifications](configuration.md#notifications).
- Read the notification through the API and examine its recorded delivery error.
  If the bot is not in the channel, invite it. If Slack finds no channel, check
  the channel ID.
- If it is an in-app gate, answer from the subject page.

Notification failure deliberately leaves the run parked and resumable.

A gate times out after 14 days and the run fails with a gate-timeout failure
code. Cancelling a parked run clears the ask and frees its subject slot.

A run that is still parked after this timeout has no worker, for example a run
that an older application version started. No reply can answer it, and it holds
its subject slot. The `cancel_stale_parked_runs` task runs every hour and cancels
each run that is still parked one hour after this timeout. The run's failure is
"No worker continued this workflow after its question expired." The next start on its subject
opens a new run.

### A Software Factory build waits for the review on a local install

The run waits at "Waiting for the review" because a local install's GitHub App
has no webhook. Cancel the run, or see [Webhook caveat](full-local.md#webhook-caveat).

### Files are missing after a usage-limit wait

After a [usage-limit wait](configuration.md#harnesses), the agent's files are
back only when the call continues the session of the call that the limit
stopped. The checkouts of Druks, `~/work/repo` and `~/work/related`, never come
back: the agent must push what it keeps there. Search the Druks log for the id
of the stopped call:

- "Druks kept no files of agent call `<id>` for the call after its usage limit:
  the files in the work root take more than 104857600 bytes" means that the
  agent wrote more than 100 MiB outside `~/work/repo` and `~/work/related`.
- Another reason after "Druks kept no files of agent call `<id>`" means that
  Druks could not read the box before it went.
- "Druks could not put back the files of agent call `<id>`" means that the new
  box refused them. The reason follows.

## A run is `failed`, `cancelled`, or `orphaned`

Use the state to select the next action:

- If the state is `failed`, examine the error text, last agent call, transcript, and stderr.
- If the state is `cancelled`, identify the operator or app reaction that stopped it.
- If the state is `orphaned`, do not attempt a resume. Its DBOS workflow row is absent.

Do not edit `durable_runs.state`. DBOS determines it, and the application cannot write it.
Do not mark an orphaned run as scheduled. Preserve the database. Determine why
the DBOS system state disappeared or why Druks uses the wrong database.

### A run is cancelled after its file changed

When Druks starts, it cancels each live run of an App, Workflow or Watcher file
whose workflow changed or went away since the run started. It cancels the run
before DBOS can recover it. With [the app server](deployment.md#the-app-server),
an install cancels these runs too. The failure of the run is "The file of the
workflow changed while it worked". Druks posts the cancel to the chat that
started the run and updates the status message of the run. Start the workflow
again.

Druks also cancels each workflow that the run called with a `uses` step on a
Workflow file and waits for, when that workflow has not ended. The file of such
a workflow did not change, so its failure is "The file of a workflow that
called this workflow changed while it worked". Start the calling workflow
again, and it calls the workflow again.

A run of a Python workflow, or the cron run of a file workflow with no record, has
no such check. See [Update and redeploy](deployment.md#update-and-redeploy).

### A run fails because the code of its workflow changed

After a restart, DBOS replays each live run on the new code. When the new code
has another step at a place where the run recorded a step, the run fails.
Within five minutes, Druks records the failure: "The code of the workflow
changed while it worked". The failure names the step that the run
recorded and the step that the code now runs at its place. Druks clears the
run's ask and tells the person, as for any failed run.

**Retry** starts the run again at that step, on the new code. The steps before
it keep their results. Druks records the failure only for a run that failed in
the last day and that nobody retried before then.

With [the app server](deployment.md#the-app-server), a run also fails for these
reasons after an install of a new version of a Python package:

- **"The workflow took another way than before"** means that the new code has another
  operation at a place where the run recorded one. **Retry** starts the run again at
  that operation, on the new code.
- **"The code of the workflow cannot read the saved result of its operation …"**
  means that the new code expects another type of result there. **Retry** does this
  operation again, with its writes.
- **"The new code of the workflow does not take the input of this run"** means that
  the inputs of the workflow changed. A retry keeps the input, so start the workflow
  again.

### A run fails at its repository

A run with a repository reads the head commit of the repository when it
starts, and clones it before each step that opens a box. Its failure names the
cause:

- "Druks cannot read the repository … It does not exist, or it is private and
  the GitHub App … is not installed on it": check the name of the repository,
  or install the App on it. Druks did not read again, and started no box.
- "Druks could not read the head commit of the repository …: GitHub answered
  with the status …" or "…: GitHub did not answer": Druks read five times.
  Start the workflow again later.
- "The GitHub App does not cover the repository …": install the App on the
  repository, or remove `github.write` from the step.
- "The repository … is empty": push a first commit.
- "The commit … that the workflow uses is no longer in the repository", for
  example after a force push: start the workflow again.
- "git clone … failed": the step fails with the reason of git. A clone has 600
  seconds.

See [A run in its repository](manifest-files.md#a-run-in-its-repository).

### A cron tick starts no run on a row

A workflow with `skipUnchanged` starts no run on a row whose repository has no
new commit since the last finished run of the workflow on it. The Schedules
page counts these unchanged rows. Push a commit, or start the workflow on the
row by hand. Remove `skipUnchanged` to start each row at each tick.

A row that holds a sign-in starts as its owner. When Druks refuses the owner,
the row gets the feed line "… on row …: … cannot use the app …". Ask an admin
to add the owner to a team that lists the app; the next tick starts the row.
See [A row that holds a sign-in](manifest-files.md#a-row-that-holds-a-sign-in).

See [A start by a schedule](manifest-files.md#a-start-by-a-schedule).

### An add says you have no sign-in to a service

"You have no sign-in to … as '…'. Connect it in Settings, or give one of your
sign-ins: …" means that the value names no sign-in of the caller to that
service. Give one of the sign-ins that the line lists. When it lists none, or not the one you want, connect the
account to the service in Settings, then add the row again. Nobody can give the
sign-in of another person.

A row whose key is the sign-in of another person is not on your board, and
each action on it answers "Druks has no … with the id …".

See [A row that holds a sign-in](manifest-files.md#a-row-that-holds-a-sign-in).

### A step fails at its sign-in

A step that gives its box the sign-in of its row fails the run before the box
starts:

- "… The sign-in to … of this row is revoked. Connect it again in Settings,
  then start the workflow again." The owner of the row signs in to the service
  again in Settings. A new consent of the same sign-in keeps the row.
- "… belongs to another person. …" The run is not the run of the person who
  signed in. Start the workflow as that person.
- "… does not grant …" The sign-in is older than the access that the step
  names. Connect it again in Settings, so that the consent screen asks for
  it.

A step with `actor` takes the sign-in of the user that it acts as, and its
messages name that user in place of the row:

- "… allows the app '…' on more than one sign-in to …" The user clears the
  checkbox of the app on each sign-in but one, in **Settings → Connections**,
  on the page of the service.
- "… allows the app '…' no more. …" The user cleared the checkbox of the app
  while the run waited. The user ticks it again.
- "… who cannot use the app '…'. …" An admin adds the account to a team that
  lists the app, or a person gives the row another user.
- "… and no user of Druks has it. …" The username that a step or a start gave
  names no account. Give the username of a user who can use the app.

See [The sign-in in a box](manifest-files.md#the-sign-in-in-a-box) and
[A step that acts as a user](manifest-files.md#a-step-that-acts-as-a-user).

### A watcher is not on the Schedules page

The Schedules page omits all watchers. Open **Studio → Watchers** as an admin.
If the watcher says **Paused**, select its row and then **Resume**.
If it says **Nothing takes its event**, name the event in the `saves` of a
record or the `onEvent` of a workflow, or subscribe in Python. Then restart Druks,
or run `druks apps install` with [the app server](deployment.md#the-app-server).
See [A Watcher file](manifest-files.md#a-watcher-file).

### A watcher polls nobody

In **Settings → Connections**, open your sign-in. Allow a workflow
or an app that takes the event. A Python subscriber alone cannot start a poll
on your sign-in. If the service revoked your sign-in, connect it again.
See [A workflow on a sign-in](manifest-files.md#a-workflow-on-a-sign-in).

## A run repeats or does not reflect new settings

Completed durable operations reuse their recorded result. Settings read inside
a step remain the values that the run captured. A later settings edit affects a
new operation or run, not a completed checkpoint.

If an interrupted step repeats a side effect, that step lacks adequate
idempotency. The recovery guarantee is “reuse completed operations,” not “an
arbitrary line of Python executes exactly once.”

If two starts for the same subject return the same run ID, deduplication
operates correctly. Druks permits one active run for each workflow kind and
subject. Cancel
or finish the active run before expecting a new id.

## `druks check manifest --step` needs a configured install

`--step` runs a step in a box of the install, as the person that `--account`
names, so it reads the configuration of the install. The command finds
`druks.toml` in the current folder, or the file that `DRUKS_CONFIG` names. Run
it on the host of the install, in the folder of `druks.toml`, or set
`DRUKS_CONFIG` to its path. A check without `--step` needs no install. See
[Try one step](manifest-files.md#try-one-step).

## The app server

These apply to an installation with [the app
server](deployment.md#the-app-server). Some features work only without it. See
[What the app server does not
run](deployment.md#what-the-app-server-does-not-run).

### "Druks is starting its apps. Try again in a moment."

`web` started and is not connected to its app server yet. It connects in the first
seconds, or starts a new app server, which takes about as long as
`druks apps install`. If the answer stays, read the log of `web`:

```bash
docker compose logs web | grep "app server"
```

"Druks could not connect an app server" is followed by the reason. Fix it, then
run `docker compose exec web druks apps install`.

### `druks apps install` refuses

The command prints the reason, and the apps run as before:

- **A line that starts with a file name** is a refusal of the check. Fix the
  file. `druks check manifest` shows the same lines.
- **"The app … does not load in the app server"** names an app whose code or files
  the app server cannot load, with the error. An app with a `@task` is one such
  case: the app server runs no task. Use a `Workflow`. See the [other
  cases](deployment.md#what-the-app-server-does-not-run). To run the other apps
  without it, set `enabled = false` under its `[apps.<name>]` in `druks.toml`,
  then restart `web`.
- **"The App file … changes the type of the field …"**, and each other line
  about a table, is the refusal of
  [the tables of an App file](manifest-files.md#install-an-app-file).
- **"Squawk found a risk in the changes of the tables"** is followed by a line
  for each finding. Read them, then
  [confirm the changes](deployment.md#confirm-a-change-of-a-table) or change the
  App file or the migration. See also
  [At a start of `web`](deployment.md#at-a-start-of-web).
- **"Squawk, which examines each change of a table, does not start"** and
  **"Squawk did not examine the changes of the tables"** mean that the program
  `squawk` is missing or broken. It is a part of the Druks image, so run the
  installer again. `--confirm` does not go around this refusal.
- **"Druks cannot open the apps database with the login of the tables"** means
  that the login `druks_apps_tables` does not exist, or that `web` could not set
  its password. Run the installer again. On a
  [Postgres that Compose does not run](deployment.md#a-postgres-that-compose-does-not-run),
  the log of `druks init-db` gives the SQL for an administrator.
- **"Git cannot get the commit …"** is followed by the error of Git. Make sure that
  the commit is pushed. A private repository needs `--token-stdin`.
- **"The app server cannot build the package"**, **"The app server cannot
  install the packages"** and **"The app server cannot download the dependencies
  of the packages"** are followed by the error of the tool. See the rules for [a
  Python package](deployment.md#install-a-python-package).
- **"The migrations of the app … do not fit its tables"** means that the commit does
  not have the revision of the tables. Install a newer commit.
- **"The migrations of the app … cannot become SQL"** names a migration that reads the
  database, or a colon in its SQL that names no value. See
  [the tables of a Python app](deployment.md#the-tables-of-a-python-app).
- **"Druks did not move the rows of the table …"** is followed by the row that does not
  fit, or by an encrypted value that no key in `secrets_key` opens. A link can also fail
  for [two tables that link each other](deployment.md#the-tables-of-a-python-app). The
  rows are still in `druks`.
- **"The new app server did not answer in 90 seconds"** means that Drukbox started
  no app server, or that the app server stopped. `docker compose logs drukbox`
  shows the end of the log of the app server.
- **"This installation has no app server"** means that `DRUKS_APP_SERVER_IMAGE` is
  empty. See [The app server](deployment.md#the-app-server).

### An install went live, and the log of `web` has an error

`web` uses the new app server. The command does not print these errors:

- **"web uses the new app server, but did not update all of its tools …"** is
  followed by the error. Fix it, then run `druks apps install` again.
- **"Druks did not delete the host …"** means that the app server of before
  still runs. See step 4 of [Turn the app server
  off](deployment.md#turn-the-app-server-off), and use the host of the message.

## An app does not load

Run `druks doctor` and inspect the boot error. Typical causes:

- The entry-point key does not equal `App.name`.
- Duplicate installed distributions register the same name.
- The entry point does not resolve to an `App` subclass.
- An app table does not have its `<name>_` prefix.
- A capability is in `workflow.py` or `webhook.py` instead of a discoverable
  `workflows.py` or `webhooks.py` leaf.
- The app import raised an error.

The loader fails loudly because the app name owns API, settings, and
migration namespaces. See [writing an app](writing-an-app.md).

## Druks refused a skill collection

The Skills page shows the reason under its title. See
[Skills](configuration.md#skills) for how a collection is read.

| Message | What to do |
| --- | --- |
| This folder has no SKILL.md. | Pick the folder that holds the skill folders, or a skill folder itself. |
| No SKILL.md found. Each skill is a folder with a SKILL.md. | Give each skill a folder with a `SKILL.md` in it. |
| That folder is larger than 25 MB. Upload only the skill folders. | Pick a smaller folder, or move large files out of the skill folders. |
| Too many files. Maximum number of files is 1000. | Pick a folder with fewer files under its skill folders. |
| Upload one folder. | Pick one folder; the upload refuses files from two top folders. |
| Unsafe path: … | Rename the file or folder named in the message. A path cannot hold `..`, `.`, an empty part, or a backslash. |
| The same skill name is used twice: … | Give each skill its own `name` in its `SKILL.md`. |
| Skill names already installed: … | Another collection has a skill with that name. Rename the skill, or remove that collection. |
| A folder named … is already uploaded. | Press **Upload again** on its card, or remove it first. |
| This collection comes from a folder. Press Upload again. | An uploaded collection has no repository to sync. |
| This collection comes from a repository. Press Sync now. | A collection of a repository reads its repository, not a folder. |
| Not a repository on github.com, gitlab.com or …: … | Give the URL of a repository on GitHub, GitLab.com, or the host on the Forgejo card. |
| gitlab.com needs the service gitlab. Turn it on with [services.gitlab] in druks.toml. | Turn on GitLab, then connect its card. See [GitLab](services/gitlab.md). |
| Not a repository on github.com or gitlab.com: …. A Forgejo host needs the service forgejo. Turn it on with [services.forgejo] in druks.toml. | Check the host of the URL. A host other than GitHub and GitLab.com is a Forgejo host: turn on Forgejo, then connect its card. See [Forgejo](services/forgejo.md). |

When the skills of a repository do not change after a push, check that Druks
receives the push events of the repository: the GitHub App is installed on it,
or its GitLab or Forgejo webhook sends pushes. Druks starts the sync a few
seconds after the last push. A sync that Druks refused, or that could not reach the
repository, sends each admin a notification with the reason.

## A browser profile does not work

[Browser profiles](configuration.md#browser-profiles) describes which profile a
run gets.

### "No browser profile for the site is ready"

The account of the run has no profile for the site, and the installation has no
shared one. Make a profile in **Browsers**, or ask an admin to make a shared
one.

### "Nobody has signed in to the browser profile for the site yet"

The profile exists, but nobody has signed in to it. Its person clicks **Log in**
on the profile. An admin does so for a shared profile.

### "The browser profile for the site is stale" while a shared profile is Ready

The account of the run has its own profile for the site. An own profile wins in
every state, so the run does not use the shared one. Click **Log in** under
**Needs attention**, or delete your profile to use the shared profile.

### An agent in a chat says it is not allowed

The tool answers "The person has not allowed you in this chat to use the
browser profile for" the site. The person has not allowed the agent in this
chat, or the permission ended after 30 days. The person clicks **Allow** on the
card under the reply. In a channel, the person opens the link to the chat first.
See [Browser](chat.md#browser).

### An agent in a chat says that no profile is ready

The answer starts with "The person has no browser profile for" the site, "Nobody
has signed in to the browser profile for" the site, or "The browser profile for"
the site "is signed out". The person clicks **Sign in** on the card under the
reply. In a channel, the person opens the link to the chat first. The entries
above give each cause for a run.

When the answer of `browser_navigate` has `notSignedIn`, the page opened with
nobody signed in, because the profile for the site is not Ready. The reply shows
no card. The agent calls `browser_sign_in` when the request needs a sign-in, and
the reply then shows the card.

### The browser card has no buttons

A message came after the reply, so the card is answered. Ask the agent again.
When the card says that the agent can use your browser profile, the agent has it
already.

### "A later message answered this card. Ask the agent again."

Someone clicked the card after a later message in the chat. Ask the agent
again.

### The agent did not go on after the sign-in

The agent goes on only after a sign-in that its card opened, and only while the
reply is the newest message of the chat. A sign-in from Settings, or a message
before **Save**, starts no turn. When the card shows **Allow**, click it. Else
ask again in the chat.

### An agent gets "No turn runs in this conversation"

In a chat, a browser tool works only while a turn runs. A schedule gets "A
schedule gets no browser". Outside Chat, the agent of each instruction of a
manifest file gets a browser, and so does the agent of an instruction of an app
with `browser`.

### The sign-in window closes and says why

The sign-in window shows why Druks closed it, and a **Reload** button. **Save** and
**Cancel** are then not available. Druks also logs the reason. The log line starts
with "Closed the sign-in window socket of browser profile" for a window that waited
too long, and with "Refused the sign-in window socket of browser profile" for each
other reason:

- "This sign-in window waited too long, and Druks closed it." Druks closes a
  window 30 minutes after it opens. **Reload** opens a new one.
- "No sign-in window is open for this profile." The page connected to a window
  that was saved, cancelled, or closed after it waited too long. **Reload** opens a
  new one.
- "You opened Druks at an address that it does not expect." The host of the page
  is not the host of `urls.endpoint`. Open Druks at that address. When
  `urls.endpoint` is empty, an edge that rewrites the `Host` header causes it. See
  [Configuration](configuration.md).
- "Your account cannot open this browser profile." Sign in to Druks as the owner
  of the profile, or as an admin for a shared one.

When **Save** or **Cancel** finds no open window, and the page shows no reason yet,
the page shows "This sign-in window is no longer open." and **Reload**.

### The profile is signed out again after some days of use in a chat

A browser in a chat does not save its state back to the profile. On a site that
renews its login at each visit, use in a chat does not keep the login fresh.
When an agent finds your profile signed out, click **Log in** in **Browsers**.
For a shared profile, an admin opens the link in the notification.

### "nft could not load the ruleset"

The browser did not open, because Drukbox could not load the rules that keep a
browser to public addresses. Drukbox runs `nft` in the browser container right
after the container starts. When `nft` fails, Drukbox removes the container. The
message ends with the answer of `nft`.

"nft: not found" means that the browser image has no `nft`. The browser template
of Druks installs the `nftables` package. An image of your own must have it too.

### A site on a private address does not open

A browser reaches public addresses only, so an intranet page or another private
address does not open. [Browser profiles](configuration.md#browser-profiles)
describes the one exception, an egress proxy.

### A form on the site does nothing

Read only is on, so the browser drops each request that is not a GET. The owner
turns Read only off on the profile. If the app declares `read_only=True`, the
browser stays read only.

### "already has a persisting writer"

An app that declares `persist=True` writes the profile back after each run.
Another run holds the profile now, and Druks refuses the second run. Run again
when the first run ends. A shared profile makes this more frequent, because the
runs of each person use it.

### Each profile shows Needs login after an upgrade

The upgrade to profiles that belong to one person deleted each stored profile.
Each person signs in again. An admin makes each shared profile again.

## Create a useful incident report

Record:

- The Druks image tag and `git` revision if you use a checkout
- The sandbox provider name and installation shape (`exe`, `docker`, or generic remote)
- The affected workflow ID, subject, state, and last agent-call ID
- The `druks doctor` output
- The applicable web and Drukbox logs without secret values
- The error point: before a completed step, during a gate, or after a deployment.

Do not include `druks.toml`, `.env`, PEM files, OAuth grants, sandbox credential
files, or raw MCP tokens.
