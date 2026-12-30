---
title: "Concepts and guarantees"
description: "Understand Druks ownership boundaries, durable recovery, gates, instructions, events, and access topology."
icon: "blocks"
---

## The problem Druks solves

Agent apps routinely cross boundaries that do not fit a request handler. They
call slow models, provision machines, wait for people, and react to webhooks.
They can also outlive a process or deployment. A retry of the full script costs
time and can cause a side effect again. One long-lived process does not provide
recovery.

Druks separates durable control flow from app code. DBOS records workflow
progress in Postgres. Druks layers workflows, instructions, gates, subjects, events,
settings, and app loading on top, then exposes their state through an API and
dashboard.

## The app boundary

An app is an independently packaged Python distribution installed into the same
environment as Druks. Its package registers an `App` subclass:

```toml
[project.entry-points."druks.apps"]
night_watch = "druks_night_watch.app:NightWatch"
```

At boot Druks resolves installed entry points, imports each app's models
and role modules, and mounts its routes under `/api/<name>`. The entry-point
name must match `App.name`. The same name scopes:

- The API namespace
- The default `<name>_` table prefix
- The app's Alembic version table
- App setting keys.

### Druks owns

- Durable execution, queues, schedules, run state, cancellation, and gates
- Instruction descriptors, harness dispatch, and sandbox access
- Subject timelines, the event feed, signals, webhook dispatch, and notifications
- MCP and skill delivery, settings, MCP secret encryption, and diagnostics
- The FastAPI server, shared dashboard shell, and app loading.

### An app owns

- Domain workflows, their subjects, and their start policy
- Instructions, prompts, and structured output contracts
- Domain models, migrations, HTTP routes, and subject summaries
- Normalized event reactions and provider-specific webhook behavior
- Provider credentials and prerequisites that are specific to the domain
- Optional static frontend assets in the app package.

The bundled `software_factory` app owns projects, work items, ticket intake
(Linear, Jira, or the local board), GitHub branches, pull requests,
coding-agent policy, and dashboard pages. These
features are examples, not platform guarantees.

## Durability and recovery

A workflow defines either:

- **Single-step:** `run()` is one durable operation.
- **Multistep:** `run_multistep()` provides replayable orchestration across explicit `@step`
  operations, agent calls, and gates.

Each completed durable operation has a recorded result. On recovery, DBOS
re-enters the workflow and returns those recorded results at the same operation
boundaries. This has several consequences:

- Druks reuses completed checkpoints. An agent call uses its checkpoint
  or the checkpoint of the enclosing step.
- Ordinary orchestration code can run again to rebuild in-memory decisions.
- Plain instance attributes are working memory, not a separate persisted object.
- Code that stops inside a step can run again.
- External side effects inside a step require stable idempotency keys.
- A workflow structure change can affect active runs. Treat the change as a
  deployment compatibility decision.
- A recovered run shows in [traces](configuration.md#traces) as a second trace.
  Each completed step shows again there as a short span: Druks reads its
  checkpoint. Code outside a step runs again, so the spans of that code show
  twice.

An agent process in a sandbox survives a worker crash. The recovered agent
call finds the sandbox of the call that was running through the run's identity,
attaches to the process, and waits for its result. If the sandbox is gone, the
call starts again on a new one.
[Chat](chat.md#execution-and-recovery) has a separate live-session lifecycle.

## When Druks fits

Druks is for apps whose work crosses process lifetimes. This work can include
durable operations, isolated agent calls, external triggers, and waits. It is
also useful for independent app packages that share one operating substrate.

It is not an agent model SDK, a sandbox provider, or a reason to wrap a
single short model call in a workflow. Drukbox owns host provisioning, and an
app still owns domain policy and side-effect idempotency.

### State has one lifecycle owner

The `durable_runs` row stores the Druks-owned facts DBOS has no slot for: the
current gate ask, the failure text, and timestamps. The run's subject lives on
the DBOS workflow itself as custom attributes. `workflow_status` alone answers
"runs for this subject." The run row does not store the app —
it is workflow-class metadata, derivable from the run's `kind` through the
app registry. The API reads the row's lifecycle state from DBOS workflow status:

```text
scheduled -> running -> finished
                    \-> parked -> running
                    \-> failed
                    \-> cancelled
```

A run whose DBOS status row is missing reads `orphaned`. A run's row commits
with or after its workflow's, so a missing workflow record no longer exists, and
the run will never start. `orphaned` is terminal.

Subjected workflow starts use DBOS queue deduplication per workflow kind and
subject. A duplicate start returns the active run's id. Druks does not impose
that policy on subjectless background runs.

## Inbox

Druks opens the Inbox at `/` after you [set up a model](chat.md).
**Needs you** lists open questions, proposed lessons and notices that
need your action. The newest items come first. The Inbox tile and the tab
count the same items. A zero count stays hidden.

- A workflow can ask you a question if you can use its app or it comes
  from a Workflow file. You see questions for your account and the default
  account. If the workflow names an [approver](writing-an-app.md#wait-for-input),
  only that person sees the question. Each workflow has its own entry, even
  when two workflows ask about the same row.
- A question from an agent in one of your web chats opens that chat. Your
  next message there closes the question. Draft previews stay out of the list.
- You can decide on a [lesson](chat.md#lessons) if you can change the agent.
  Select **Accept** or **Decline**, or open the agent page to edit the rule.
  If your web chat already asks about the lesson, you see only the question.
  A decision removes the item from everyone's Inbox.
- A notice from **Druks** tells you when a login will expire or a subscription
  has disconnected. Select **Open Providers** and sign in again to clear
  the notices for that login. A notice also tells you when a service ended
  your sign-in to it. Select **Open Connections**, and connect the account
  again or disconnect it to clear the notice. If a shared browser profile
  signs out, each admin gets a notice. When one admin signs in again and
  saves the profile, the notices for that profile move to **Done** for each
  admin.

**Updates** has its own count. It does not change the number on the Inbox
tile. You see the failures of your workflows and of the default account, and
those that wait for a usage limit. Each row shows the latest failure of each
workflow on it. A workflow without a row shows its latest failure for each
account and for each item of a schedule. Open a failure to see its cause
and events. If the card names a sign-in, use its link to sign in again. Select
**Start it again** to retry the workflow. A new start of the same work clears
the failure. The failure also leaves the list when its row is deleted.
When work continues after a usage limit, the wait leaves the list. A workflow
that finished for a web chat stays in the list until you see it in the chat.
A review of a chat for a [lesson](chat.md#lessons) of its agent shows only to
the default account, because its prompt holds the chat.

Admins also see files that are not valid, local watchers whose events nothing
takes, and skill collections that did not sync. Open the file to correct it
or **Open Skills** to sync the collection. Correct an
[Agent file](manifest-files.md#an-agent-file) on the server. A failed sync stays in the list
until a sync succeeds, even when Druks sends no new notice.

**Done** lists the workflow questions that waited for you and your
resolved login notices, newest first. Open an item to see who answered
and when. The card shows the original question, the answer and any note.
If a coworker answered, you see their username. An answer through a link
can have no name. Select **Load older items** to see the next page.
Answers to chat questions stay in Chat.

The first item opens beside the list. On a narrow screen, select an item
to open it and use **Back to the list** to return. The times use your time
zone. A dot marks an item with an unread notice for you. Opening the item
marks only that notice as read. In **Needs you** and **Updates**, the item
stays in the list without the dot until its cause goes away.

Answer a workflow question on its card. You can also open the row in
the app or open the workflow if it has no row page. The link identifies
the workflow and the time it asked the question. Druks checks that time
when you answer. If the question changed, open the new one in the Inbox.
When the workflow has a web chat that Druks made for you, **Open the chat**
opens [that chat](chat.md#start-a-workflow-from-a-chat).
If someone else answers the open question, its card stays, with your draft,
until you select another item.
For an external question, follow the link to answer at the source.

After you answer, Druks shows a message, moves the question to **Done** and opens
the next one. When nothing needs you, use **Start a workflow** to open
Workflows or **Open Chat** to talk to an agent. To follow work in progress,
open the page of its row, of its workflow or of its chat.

## Waiting for people and systems

A `Gate` defines a typed reply and a durable receive topic. When a workflow
waits at a gate, Druks:

1. Releases each warm sandbox that the workflow holds.
2. Records `parked` and the request for the operator.
3. Sends an optional notification.
4. Suspends the workflow until a reply arrives or the 14-day timeout expires.
5. Clears the gate and returns the validated reply after the workflow resumes.

Each parked round accepts one answer through an idempotency key. In-app review
requires a subject because the subject read-side is where the question appears.
A subjectless custom gate that overrides `on_wait()` tells someone there. Without
the override, Druks tells the account of the run of the gate's ask, its
`input_request`, as for a park with a subject. A subjectless gate with neither
fails instead of creating an invisible wait.

Cancellation clears the outstanding ask and asks DBOS to cancel the workflow.
A parked subject then releases its deduplication slot so another run can start.
A cancel also stops the workflow step or the agent call that is running,
within a few seconds. Druks stops the process of a running agent in its
sandbox. The agent call ends as failed, with the cost that its harness can read
at the stop.

A cancel of a workflow also cancels each workflow that it called with a `uses`
step on a Workflow file and waits for, when that workflow has not ended, and
each workflow that this one called in the same way. Each of them is cancelled
as above. See [Install an App file](manifest-files.md#install-an-app-file).

## Instructions, harnesses, workspaces, and sandboxes

These terms describe different ownership layers:

| Layer | Responsibility |
| --- | --- |
| Instruction | App-owned prompt, output contract, and run timeout |
| Harness | Platform adapter that invokes an agent CLI for a model |
| Workspace | App customization of what a call receives, such as a cloned repository |
| Sandbox | Drukbox-provisioned isolated host where the harness process runs |
| Provider | A Drukbox backend name that supplies the host. `docker` and `exe` select install shapes |

Each agent call validates a strict Pydantic output contract. It records model
and cost metadata. It also stores the transcript, stderr, prompt, output, and a
secret-free capability manifest. The model choice determines the harness.
[`[sandbox].provider`](configuration.md#sandboxes) names the sandbox provider.
With no value, the configured Drukbox service uses its default. Workflow
authors do not write provider-specific execution code.

By default, each agent call uses an ephemeral sandbox. A workflow can retain one
warm sandbox across a segment. Druks releases it before a gate, during a
`sleep`, at workflow exit, and when an agent call needs other secrets than the
sandbox holds. Workflow sandboxes have a thirty-minute lease. Druks renews the host and
its identity when a call starts and every five minutes while the workspace is in
use. A renewal that fails is tried again at the next tick. An idle or abandoned
host expires after its last lease. Store durable state in an external system such
as Git, not only on the VM.

A sandbox never holds a subscription token. Druks gives each sandbox that
fetches one an identity at its issuer, before Drukbox provisions it. The
identity names the account and its scope. A workflow identity also names its
run. A Chat identity has no run and expires with its lease. The identity keeps
a hash of a random bearer and one secret ref per secret the sandbox
holds: the Drukbox name, the vault row, and the resource. The row can be the
GitHub App key, a pasted token, or a provider subscription. A replay after a
crash finds the sandbox through the run's live identity with the same scope.
Drukbox holds the bearer in the sandbox's issuer entry and fetches the token
from the Druks issuer, `GET /api/secrets/<identity id>/<name>`. The sandbox
sees a placeholder in the variable the entry names. Claude gets it in
`ANTHROPIC_AUTH_TOKEN`. A run that includes the person's subscription apps
moves it to `CLAUDE_CODE_OAUTH_TOKEN` before the command. The Codex run wrapper
writes it into
`~/.codex/auth.json` beside a sentinel refresh token, so Codex never refreshes
inside the sandbox. The issuer answers a fresh token at once. A token inside
its refresh margin rotates first, while the subscription is idle or the token
is urgent. One rotator runs at a time, and
new calls wait for it. After a rotation, Druks requests a refresh from the secrets
exchange for every live sandbox on that subscription. A provider can revoke
the previous token at the rotation. Each change to a credential that sandboxes
fetch from the issuer, such as a rotation, a reconnect, or a disconnect, also
queues a refresh with the change. The issuer records which state of the
credential each sandbox last got, so Druks knows the sandboxes that still hold an
older value. It asks Drukbox to refresh those, again and again for about four
minutes, until each one comes back to the issuer. A sandbox that comes back gets
what the issuer answers then, and after a disconnect that is nothing. A sandbox
that does not come back in that time keeps the old value until it expires. A
provider API key is a fixed value in the sandbox, so a new key reaches only new
sandboxes. Druks also keeps what each sandbox gets for a secret, each time it
changes: a fingerprint of the value and its expiry, never the value, or the
reason that the sandbox got none. The record stays after the run ends, and an
agent reads it with [`list_run_secrets`](connect-your-agent.md). Druks revokes
the identity when it
releases the sandbox, and a terminal run denies every fetch. An hourly task
releases the sandbox of a run that ended without its cleanup. The identity
expires with the sandbox lease.

## Events, signals, webhooks, and subjects

A subject is the object of a run. It is always a class that represents an app
row or an identity. The workflow declares the class. Thus, Druks knows the
subject kind before a run exists. Only the subject type and ID travel with the
run. A run can outlive its subject row.

Each run action enters an append-only
event log. Apps add domain events and a summary for each subject class. Druks
supplies pagination, activity composition, and a live fact feed. The client
owns the words that describe a subject.

Signals connect producers to app reactions. The publisher waits for their
delivery. Delivery occurs at least one time. A webhook error tells the provider
to send the webhook again. Durable lifecycle publishers also retry. Thus,
subscribers must be idempotent.

Webhook classes authenticate and normalize provider deliveries before
publishing signals. The framework supplies routing and deduplication. An
app or integration owns the provider payload and domain reaction.

## Settings and capabilities delivered to agents

Configuration has two planes:

- **Deployment:** `druks.toml` configures the deployment and creates the process environment.
- Postgres settings configure installation defaults, personal preferences,
  app and workflow settings, instruction overrides, notifications, MCP servers, and skills.
  See [personal and installation settings](configuration.md#personal-and-installation-settings)
  for execution defaults and timezone rules.

Druks keeps every secret in the vault, encrypted at rest: pasted keys, MCP
tokens, OAuth grants, GitHub App keys, and provider subscriptions. It decrypts
a row only to issue or deliver a token to an agent call. API responses and
capability manifests expose presence, never secret values.

Druks injects enabled MCP servers through the selected harness. A call receives
the enabled skills it requests, or every enabled skill when it requests none.
An instruction that lists its skills receives exactly those.
A workspace can also require an MCP server and name its vault row. Each MCP
credential is a sandbox entry that the Druks issuer answers, so no token
enters the sandbox environment.
Each agent call records its declarations and delivery so later evaluation can
distinguish capability sets without storing the tokens.

## Process and access topology

The shipped `web` process serves FastAPI, the SPA, DBOS workflows, and schedules.
Postgres stores app and DBOS state. Redis stores short-lived
coordination such as webhook deduplication, OAuth caches, and the sandbox
provisioning gate. Drukbox provisions sandbox hosts. Druks connects to them over
SSH.

Druks does not authenticate browsers. It resolves identity for each request. A
personal access token in `Authorization: Bearer` has first priority. If this
header is present, it must authenticate.

The configured `DRUKS_AUTH_MODE` handles requests without a token. In `header`
mode, the edge authenticates the operator. The edge can be exe.dev, Teleport,
or Cloudflare Access. It puts the operator email in the trusted identity
header. Druks maps this email to an account. The edge controls access, so this
mode permits account creation at first access.

Each operator account has a role, `admin` or `member`. The first account is an
admin. Each later account joins as a member. An admin changes a person's role
in **Settings → People**. Only admins can change settings and connections that
the installation shares. Druks refuses to remove the last admin.

A team is a named group of people with a list of apps. A person can be on more
than one team, and more than one team can list the same app. An admin manages
teams in **Settings → Teams**. A person with no Druks account counts as a member
of no team.

An admin can use every app, and every person can use an app that no team lists.
A built-in app is always open, also when a team lists it by mistake. A person
can use a listed app when a team that lists it has that person. Druks refuses
all other people and starts a run only under an account that can use the app.

The dock, the Inbox, the Schedules page, Activity and
its live stream, notifications, open subjects, app settings, Chat's list of
apps, and a phone number's calls show a person only the apps that person can
use. A subject that two apps work on shows the runs of the app that the person
can use, and no run of the other app. These reads list the runs of installed
apps only. When an admin disables an app, its runs leave them for everyone,
admins too.

When a person asks Chat for the work of an app that they cannot use, Chat
refuses at once and starts no run. It tells the person to ask an admin to add
them to a team that lists the app.

A run belongs to the app that declares its kind. Only a person who can use that
app reads the transcripts, files, and artifact of the run's agent calls.

The same rule decides who answers a parked run of the app. In Slack and
Microsoft Teams, only the person who started the chat can answer its question.
The answer uses the account of the chat. A click on a Slack account notification
uses the account linked to the person who clicked. Only that person sees a
refusal. The question stays open. An answer link names nobody, so it answers
only a run of an app that no team lists.

A pull request review answers a build of Software Factory when the reviewer can
write to the repository. Druks does not check the reviewer's team.

In `none` mode, Druks has no authentication and exactly one operator account.
The first visit creates this account. Public `/_external` routes stay outside
the identity gate. These routes include webhooks and the token-authenticated
notification response.

The PAT-authenticated
`/mcp` endpoint also stays outside the gate. Each route keeps its own
authentication. A harness connection adds a capability to the current
account. It is not a login. See
[configuration](configuration.md#public-urls-and-access-control) for the
trust requirements. The edge must remove client-supplied copies of the identity
header.
