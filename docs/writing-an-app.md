---
title: "Writing an app"
description: "Build a separately packaged Druks app with workflows, instructions, gates, routes, models, and migrations."
sidebarTitle: "Author guide"
icon: "puzzle"
---

An app is a Python distribution installed in Druks. It owns domain behavior.
Druks supplies durable execution and the shared services that apps run on. Read
[the app boundary](concepts.md#the-app-boundary)
before you assign ownership of a capability.

## Publish useful activity

An instruction output declares its saved result and its Activity topic:

```python
from druks.workflows import InstructionOutput


class GistOutput(InstructionOutput):
    gist: str

    def to_artifact(self) -> dict[str, str]:
        return {"kind": "markdown", "title": "Gist", "content": self.gist}

    def to_event(self) -> dict[str, str]:
        return {"topic": "gist.prepared", "summary": self.gist}
```

A workflow asks the operator to review the result. It announces the outcome that
it owns:

```python
from druks.workflows import Workflow, step

from druks_field_notes.app import FieldNotes
from druks_field_notes.models import Note


class Summarize(Workflow):
    subject = Note

    async def run_multistep(self) -> None:
        note = await self.subject
        operator_note = ""
        while True:
            result = await FieldNotes.summarize(note_body=note.body, operator_note=operator_note)
            reply = await self.review()
            if reply.action == "approve":
                break
            operator_note = reply.note
        await self.save_gist(result.gist)
        await self.announce("note.gist_approved")

    @step
    async def save_gist(self, gist: str) -> None:
        note = await self.subject
        await note.save_gist(gist)
```

The independently installed Field Notes proof app uses these classes. The
operator answers the review from the dashboard. Druks records the accepted work,
each saved result, each request, and each validated reply. It also records a
terminal failure. Authors supply no routing IDs, timestamps, sessions, or event
rows. See [Activity facts](#activity-facts-and-signals) for the ownership rules.

## Scaffold and prove the package

```bash
uvx --from druks druks create app night-watch
cd druks-night-watch
uv sync
uv run pytest
```

From a Druks checkout, `uv run druks create app night-watch` scaffolds with
that checkout's CLI instead.

The command writes a standalone `druks-night-watch` project in the current
directory. The folder and the distribution use hyphens. The app name and its
package use underscores. Its `pyproject.toml` contains:

```toml
[project.entry-points."druks.apps"]
night_watch = "druks_night_watch.app:NightWatch"
```

The app name must match `[a-z][a-z0-9_]*`, and it cannot be `workflows`: Druks
serves `/api/workflows` itself. The command also accepts the
hyphenated spelling and converts it. The name becomes the API namespace, the table
prefix, the suffix of the migration version table, and the settings namespace. The install of
the distribution is the registration:

```bash
uv pip install -e /path/to/druks-night-watch
```

At boot Druks imports installed entry points. It fails loudly on duplicate
names, a mismatched entry-point key, a malformed target, a failed import, or a
table with no prefix.

The project root also has an `AGENTS.md`. It holds the contracts that a
coding agent cannot infer from the stubs, and a link back to this guide.

The scaffold depends on the published `druks`. To develop an app against a
local checkout instead, pin it:

```toml
[tool.uv.sources]
druks = { path = "../druks", editable = true }
```

## Package layout

The scaffold separates the capability modules, which register themselves, from
ordinary package modules:

| Path | Contract |
| --- | --- |
| `app.py` | `App` subclass, instructions, app settings |
| `workflows.py` | durable `Workflow` and `Gate` subclasses |
| `tasks.py` | Optional `@task` background functions |
| `models.py` | SQLAlchemy models with `<name>_` table names, `StoredSubject` among them |
| `contracts.py` | `InstructionOutput` contracts |
| `schemas.py` | HTTP responses and subject summaries |
| `routes.py` | FastAPI routers |
| `pages.py` | `@page` declarations that return `Page` objects |
| `subscribers.py` | signal reactions |
| `hooks.py` | Optional hooks on instructions, this app's or another app's |
| `webhooks.py` | Optional authenticated provider deliveries |
| `services.py` | Optional `Service` declarations for appliance credentials at external providers |
| `migrations/versions/` | this distribution's Alembic history |
| `dist/` | optional built frontend module, mounted inside the shell (served under `/app/<name>`) |

Druks recursively discovers leaf modules named `workflows`, `tasks`, `routes`,
`pages`, `subscribers`, `hooks`, `webhooks`, `services`, and `channel`. Druks
does not discover a capability hidden in `workflow.py`. Ordinary names such as
`policy.py` and `workspace.py` have no import side effect unless a discovered
module imports them.

## Declare the app

```python
from druks.apps import App


class NightWatch(App):
    name = "night_watch"
    icon = "telescope"
    description = "Checks repositories after hours."
```

The class is a stateless installation singleton. Do not instantiate it. Druks
mounts every router found in its `routes` modules under `/api/night_watch`. It
supplies transcript routes. It serves `druks_night_watch/dist/` under
`/app/night_watch` when that folder contains `entry.js`.

An app writes files outside the database only under `App.get_data_dir()`,
`<DRUKS_DATA_DIR>/apps/night_watch`, which Druks creates on first use. A
downloaded tool binary or a tool's state directory goes there, never under
`~`. The process user has no writable home. Only the data directory survives a
release.

## Choose the right workflow shape

The parameters of `run()` or `run_multistep()` are the workflow input. Druks
builds a Pydantic model from their annotations and validates the call to
`start()`.

If the whole body is one durable operation, use `run()`:

```python
from druks.workflows import Workflow


class RecordHeartbeat(Workflow):
    async def run(self, source: str) -> None:
        Heartbeat.record(source)
```

If completed operations require independent recovery, use `run_multistep()`.
Also use it for a workflow that waits on a gate:

```python
from druks.workflows import Workflow, step


class Sweep(Workflow):
    async def run_multistep(self, repo: str) -> None:
        findings = await self.scan(repo)
        await NightWatch.write_report(repo=repo, findings=findings)

    @step
    async def scan(self, repo: str) -> list[str]:
        return await scanner.scan(repo)
```

Druks treats `run()` as one step. `run()` must not carry `@step`. DBOS replays the
orchestration of `run_multistep()`. `run_multistep()` must not carry `@step`
either. Decorate its operations that have side effects instead.

An instruction that
the orchestration body calls directly gets its own step. An instruction that a
`@step` or `run()` calls shares the checkpoint of that caller.

The checkpoint of a call in the body is `<kind>.agent.<instruction id>`. When
the body calls one instruction more than once, give each call a `step`:

```python
found = await Vendors.discover(step="scout", record=record)
more = await Vendors.discover(step="enrich", record=record)
```

The checkpoint of each call is then `<kind>.step.<step>`. `step` is not a
value of the prompt. A later call of one instruction in a run still goes on in
the agent session of the call before it. Druks refuses `step=` on a call inside
a `@step` or `run()`, because that caller is the checkpoint.

### Declare the sandbox environment

A workflow can ship the environment that its agents need as a plain shell file:

```python
from druks.sandbox import Sandbox
from druks.workflows import Workflow


class BuildSite(Workflow):
    sandbox = Sandbox(setup="sandboxes/build.sh")
```

Place the file at `site_builder/sandboxes/build.sh`, beside
`site_builder/workflows.py`. The path is relative to the folder of the module
that declares the workflow.

Druks reads the raw bytes. It does not render the file or run it during
import. Drukbox builds a reusable template from the platform base and the
script. A run waits in a visible phase while Drukbox builds that
template. A workflow with no declaration uses the platform base unchanged.

The content hash of the base and the script identifies the template. App authors do
not name provider images.

A script that is not a file beside a module, such as one that a repository
holds, goes in `script`: `Sandbox(setup=".druks/night_watch/setup.sh",
script=text)`. `setup` then names where the script came from.
`await sandbox.build(label=...)` returns the template. The run waits in the
sandbox-building phase while Drukbox builds it. A build that fails raises
`TemplateUnavailable`.

`env` sets variables when the box boots, as in `Sandbox(setup="sandboxes/build.sh",
env={"NODE_ENV": "test"})`. Its values are not secrets. The agent's box has the same size
for every workflow. Thus, Druks refuses a workflow whose sandbox sets `cpu` or
`memory_gb`. Only a [rig](#give-an-instruction-a-rig) takes a size.

Use provider idempotency keys for writes. An interrupted operation can run again.
DBOS reuses completed checkpoints on recovery. Keep decisions in replayable
control flow. Keep I/O inside steps. See
[durability and recovery](concepts.md#durability-and-recovery).

Start a workflow with an explicit subject, an instance of the class that it
declares:

```python
run_id = await Sweep.start(
    subject=repository,
    repo=full_name,
)
```

A workflow without a subject declaration passes `subject=None`. A subject has
at most one active run for each workflow kind. A duplicate start returns the
active run ID. Attribution does not change this rule. Two accounts that start
the same subject share one run.

Outside a workflow, `start()` puts a new run in the queue when the caller's
transaction commits. If the transaction rolls back, the run does not start.
Before the commit, a duplicate start in the same transaction returns the same
run ID.

When a new start must replace the active run, call `replace()` with the same
arguments. It cancels the subject's active run with the failure "A newer run
replaced this run." Then it starts a new run. `replace()` runs only in a
workflow body.

If the app requires prelaunch policy, wrap `start()` in a domain `dispatch()`
method. This method can own lookup, snapshot, or routing policy. It binds its
own database session. A workflow body can then call it.

Druks attributes a browser start with no code from the app. The request identity gate records the
resolved account. `start()` inherits it. A route does not require more
attribution code.

If the dispatcher has a better account, pass `account_id`.
For example, a webhook can resolve the ticket assignee. During a webhook
delivery that names a person, the run starts as that person's account. This
is true even when the dispatcher passes `account_id`. See
[Receive webhooks](#receive-webhooks).

The run carries its account. A body reads `self.account`, the `Account` row,
and `self.account_id`. A route takes the caller's row with
`account: Account = Depends(current_account)` from `druks.accounts`.

Every run needs a `Run.account_id`. A browser start records the authenticated
account. An unattended start records the default account. Druks refuses to
start a run before an account is available. A parked run keeps its account
after resume.

A run starts only as an account that can use the app. Druks refuses the start
for an account that a [team](concepts.md) excludes. A route answers 403. A
webhook acknowledges the delivery. The delivery changes nothing. An app makes no
check and does not catch the refusal.

Each agent call uses the installation execution defaults. Instruction overrides
replace them. Subscription billing uses the run account's subscription. The
call records exactly one billing reference: `subscription_id` or
`api_key_provider`. Druks uses that selected credential for execution.

Druks refuses a call that has no credentials. A workflow can use
different providers across its agent calls. A disconnect clears the credential
secret and retains its billing identity for call history. See
[personal and installation settings](configuration.md#personal-and-installation-settings)
for execution defaults, personal preferences, and timezone rules.

### The journal

Druks keeps a journal of the typed values for each run. Each body-level agent
call and gate reply enters it in call order. Add your values with
`self.journal.add()`. Read them by contract type:

```python
self.journal.filter(PlanData)
self.journal.latest(PlanData)
self.journal.filter(ImplementationOutput, status="success")
self.journal.filter(ReviewWork)
```

- `filter()` returns every entry of the type, oldest first.
- `latest()` returns the newest entry, or `None`.
- A keyword filter tests equality. An entry must match every keyword filter.
- `filter()` with a `Gate` class returns the replies of that gate.

Subclass `Journal` to name your projections. Declare the subclass on the
workflow:

```python
class SweepJournal(Journal):
    @property
    def findings(self) -> list[FindingData]:
        return self.filter(FindingData)


class Sweep(Workflow):
    journal_class = SweepJournal
```

The journal survives crashes without separate storage. Recovery runs the body
again with every durable call memoized. The journal then gets the same entries
in the same order.

Two rules apply:

- Druks journals only body-level calls. An agent call inside a `@step` never
  enters the journal. Neither does a call in a `run()` body, which is one big
  step. Keep that state in local variables.
- Never mutate body-held state inside a `@step`. DBOS skips a completed step
  on replay. The write then disappears.

### Announce domain events

Announce a domain fact from the workflow body:

```python
await self.announce("sweep.finished", findings=len(self.journal.findings))
```

Druks records the event in one checkpoint. It notifies subscribers in a second
checkpoint. A subscriber retry cannot add the completed event again.

Recovery
reuses completed checkpoints. An interrupted operation can run again.
Subscribers must stay idempotent. Call this method outside a `@step`.

A domain method announces through its subject:

```python
from druks.db import StoredSubject
from sqlalchemy.orm import Mapped


class Report(StoredSubject):
    published_url: Mapped[str | None]

    async def publish(self, url: str) -> None:
        if self.published_url != url:
            self.published_url = url
            await self.announce("report.published", url=url)
```

`Subject` and `StoredSubject` both supply `announce()`. Druks gets the owner from
the registered app package. The call records the subject identity, its current
key, its optional summary title, and the supplied facts. It then notifies
subscribers.

The event and every subscriber's writes commit together. In a step, put the
domain change and its announcement in one `atomic()` block. If a subscriber
fails, Druks rolls back the change with its event.

The app must prevent duplicate domain changes on webhook redelivery.

Authors supply no app ID, run ID, timestamp, or session. Frontend code owns the
wording.

### Read what the run has cost

Read the run's cost so far from the workflow body, for example for a summary:

```python
cost = await self.get_cost()
```

It is the sum, in US dollars, of the costs that the run's agent calls recorded. A
call that recorded no cost counts as zero. The read is a checkpoint. A replay
returns the cost that the run read the first time. Inside a `@step` or `run()`,
the read shares that checkpoint.

### Read how long the run's steps took

Read how much time the run's own steps and agent calls used so far. Use it,
for example, to report the time that the work took:

```python
duration = await self.get_duration()
```

It is a `timedelta`: the sum of the time that each step took, as DBOS timed it.
A wait at a gate counts nothing, whether the gate got an answer or timed out. A
`sleep` and a restart count nothing too. A retried run counts the steps that it
reused from the run that it retries. A step that still runs counts nothing.

Read the duration from `run_multistep()`, not from inside a `@step` or `run()`.
Like `get_cost()`, the read is a checkpoint.

### Schedules and settings

Set `every` to declare a cron:

```python
class Sweep(Workflow):
    every = "0 6 * * *"
```

The tick fires the workflow's body with no subject and no input. Every body
parameter then needs a default. A workflow whose runs are *about* something (it
declares a `subject`) must not start that way. Give it a `dispatch()`
classmethod. The schedule then fires `dispatch()` instead. `dispatch()` resolves
the subject and starts the real run:

```python
class Engage(Workflow):
    subject = Account
    every = "0 */4 * * *"

    @classmethod
    async def dispatch(cls) -> str:
        return await cls.start(subject=Account.get())

    async def run(self) -> None:
        ...
```

A scheduled `dispatch()` fires with no arguments. Each of its parameters needs
a default. Druks evaluates cron expressions in the installation timezone. An
operator can change the cadence or pause a declared schedule on the Schedules
page or in the app settings. Druks cannot add a schedule to a workflow that
declares none.

### Background tasks

Use a `Workflow` for work that you want on the timeline of a subject. Such work
has agent calls, gates, and operator-tunable settings. Some plumbing needs none
of that, such as periodic maintenance or a side effect that nothing waits for.
Use a `task` for it:

```python
from druks.workflows import task


@task(every="*/15 * * * *")
async def refresh_tokens() -> None:
    ...


@task(retries=4)
async def sync_labels(pull_request_id: int) -> None:
    ...
```

Call `await sync_labels.enqueue(pull_request_id=7)` from a route, a webhook's
subscriber, or a workflow body. Never call it inside a `@step`, or in a subscriber
of a `WorkflowEvent` or of an announced event. Druks notifies those subscribers
inside a step of the run.

As with a workflow, the task's signature is the wire contract. Each parameter
carries a type annotation. `enqueue()` validates the parameters and stores JSON. A
task keeps no run row and never shows on the timeline.

Outside a workflow, `enqueue()` puts the task in the queue when the caller's
transaction commits. If the transaction rolls back, the task does not run.

A task has no subject, gate, or operator settings. It cannot make agent calls.
`every=` on a task is a fixed UTC cadence that the code owns. An operator can
change only a workflow schedule, on the Schedules page or in the app settings.
`retries=` sets retries after the first attempt, both here and on `@step`.

A workflow can declare its own operator settings:

```python
from pydantic import BaseModel, Field


class Sweep(Workflow):
    class Settings(BaseModel):
        batch_size: int = Field(default=20, ge=1, le=100)

    @step
    async def load_settings(self) -> "Sweep.Settings":
        return await self.settings()
```

A read of the settings inside a step checkpoints them for replay. A direct read
from replayed orchestration lets later edits change a run that is in progress.

## Add an instruction

An instruction belongs to the app class. The operator chooses the CLI that runs
it, the model, the login that it bills, and the effort. The defaults are in
**Settings → Instructions**. The app's own page overrides them for one
instruction. `timeout` is the one setting that the app declares, because how long
a step can run is a fact about the task.

```python
from druks.workflows import Instruction, InstructionOutput


class ReportOutput(InstructionOutput):
    title: str
    body: str


class NightWatch(App):
    name = "night_watch"

    write_report = Instruction(
        prompt="night_watch/write_report.md",
        contract=ReportOutput,
        description="Turns findings into an operator report.",
    )
```

The prompt name starts with the app name. The rest is the path of the file in the
`templates/` directory of the app's package: Druks reads
`night_watch/write_report.md` from `templates/write_report.md`.

The app name and the attribute name form the instruction's id:
`night_watch.write_report`. Settings overrides, the timeline, and the step name
use that id.

An instruction that reads untrusted content, such as email or a web page, gets no
plugin state and no MCP server:

```python
    triage = Instruction(
        prompt="night_watch/triage.md",
        contract=TriageOutput,
        include_plugins=False,
        include_mcp=False,
    )
```

A workflow that sets `steps_reuse_sandbox = True` keeps one sandbox for all its
instructions. The sandbox takes its entries from the agent call that creates it.
Give such a workflow instructions that all include MCP servers, or none that do.

Call an instruction only inside a workflow:

```python
result = await NightWatch.write_report(repo=repo, findings=findings)
```

Druks renders the prompt with the current workflow, workspace, and supplied
context. It resolves the instruction's harness, model, and login in one place.
It refuses a call that has no login, before any sandbox work. Then it
provisions or attaches a sandbox, runs the CLI, validates the structured
output, and records the call.

A workflow can call an instruction more than once in a run. For example, it can
send the findings of a review back to the agent that wrote the change. Each later
call is the next round of the same task. The agent continues the conversation of
the call before it. Druks sends the rendered prompt as its next message. The
agent still has what it read and did in the earlier calls. Druks keeps the
session of each call that finished. Thus, the later call works on any sandbox.
The later call records only its own cost.

Druks prepares the workspace before every call. Keep work that must stay in a
place that the preparation does not reset, such as a pushed branch. Write the
prompt so that it holds for every round and for a call that cannot continue.
Only Claude Code keeps a session. With another CLI, every call starts a new one.
To give work a conversation of its own, start it as its own run.

Override `InstructionOutput.to_result()` to map
the strict output contract to a domain value. Override `to_artifact()` to
publish a reviewable artifact. Override `to_event()` to record that saved
result in Activity. Return a `topic` and an optional `summary` from it. An
output that returns an event must also return an artifact. Otherwise the agent
call fails with `WorkflowError`.

Druks records one Activity row with the artifact and the agent call that made it.
The row and the artifact share a transaction. Recovery reuses a completed call
and does not create a second row. Two new calls can produce two rows with the
same topic. The saved result has its own identity in each row.

When the required output fields of an agent call depend on the input, pass
`contract=OutputType` on the call. Druks uses that type for the harness schema,
validation, artifact, and result conversion. The instruction's declared contract
stays unchanged. `contract` is not prompt context. Build dynamic types with
Pydantic `create_model`. Use `to_result()` to return a stable type for durable
storage.

If an agent produces a file, use [`File` and `FileField`](files.md). The
contract declares the file. Druks transports and serves it. The app can keep its
stable reference on an app row.

An app that runs a CLI of its own inside the sandbox reads how a declared
instruction runs. It gives that configuration to the CLI. Declare the
instruction. Never call it. The operator configures it in the app's
**Settings → Instructions**. The shared defaults are in
**Settings → Instructions**. The app reads the configuration with
`get_config()`:

```python
config = await NightWatch.auditor.get_config()
config.harness
config.model_id
config.model
config.effort
config.billing
config.secrets
```

- `harness` is `"claude"`, `"codex"`, `"opencode"`, or `"pi"`.
- `model_id` is the model as that CLI names it, without the provider prefix.
- `model` is `"provider/model"`.
- `billing` is `"subscription"` or `"api_key"`.
- `secrets` holds the Drukbox entries that put the key in the VM as a
  placeholder.

`get_config()` returns an `AgentConfig` inside a workflow. This temporary value
contains shared execution settings and the run account's selected credential.
Druks resolves it at call time, as it does for an agent call. It stores no
personal preferences and has no database table. `get_config()` raises before
any sandbox work when there is no login or no key.

Under subscription billing there is no key. The VM home holds only the login of
the subscription of the agent in it. A nested CLI on another provider then needs
`api_key` billing. Under `api_key` billing, the VM holds the key as a
placeholder in the variable that the entry names: `ANTHROPIC_API_KEY`,
`OPENAI_API_KEY`, or `CODEX_API_KEY` for Codex. A nested CLI reads it from the
environment. The [configuration guide](configuration.md#harnesses) lists the
variable, host, and header for each harness.

### Give an instruction a service secret

An instruction that calls a provider from its sandbox lists the secret that it
needs. The [service](#declare-a-service) declares the one host that its secrets
can go to:

```python
class Acme(Service):
    host = "api.acme.example"

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    class Settings(BaseModel):
        webhook_secret: SecretStr = Field(title="Webhook secret")


class NightWatch(App):
    name = "night_watch"

    write_report = Instruction(
        prompt="night_watch/write_report.md",
        contract=ReportOutput,
        secrets=(Acme.fields.api_key,),
    )
```

`Acme.fields` holds every field of the service's card by name. The card holds
the fields of `Settings` and the credential fields of each way, such as
`api_key`. The sandbox of each `write_report` call holds a placeholder in
`ACME_API_KEY`: the service slug and the field name, in upper case. The secrets
proxy puts the key in an `Authorization: Bearer` header only on requests to
`host`. The sandbox never holds the key. Nor does it hold `webhook_secret`,
which no instruction lists.

Druks refuses to load an instruction that lists a field that is not a secret.
It also refuses a field of a service with no `host`, or of a service that
declares `jwt`. If a service with `required = False` is not connected, the
sandbox gets no variable for it. The prompt must handle that case.

A call takes more secrets for that call alone, as
`await NightWatch.write_report(secrets=(Acme.fields.api_key,))`. The sandbox
holds them beside the secrets that the instruction lists. A secret of a call
always needs its card: if the card does not hold the secret, the call fails
before its sandbox starts, also for a service with `required = False`.

The sandbox also gets each fact of the card of a listed secret as a variable. A
fact is a field of the card that is not a secret. Its variable has the same
form, such as `ACME_ACCOUNT_ID` for the field `account_id`.

A workflow that sets `steps_reuse_sandbox = True` binds the secrets and the
facts of the call that creates the sandbox. Give the instructions of such a
workflow the same `secrets`.

For a credential that depends on the subject, such as one account's connection,
override [`get_secrets(subject)`](#customize-the-workspace) on the workspace.

A call also takes a `SandboxSecret` from `druks.sandbox`, such as one person's
sign-in for that call alone:
`secrets=(SandboxSecret(name="acme", secret_id=connection.id, host=Acme.host),)`.
The sandbox holds a placeholder in `ACME`, the name in upper case (`GH_TOKEN`
for the host `github.com`), and the secrets proxy puts in a fresh access token
only on requests to `host`. Druks
refuses a `SandboxSecret` with no `host`. Druks checks no owner of a
`SandboxSecret`: your code decides whose sign-in the sandbox holds, so give
only the sign-in of the account of the run. An App file does that check for
you: see [The sign-in in a box](#the-sign-in-in-a-box).

A person's own sign-in needs no list. If a service has OAuth endpoints and a
`host`, each operator's Chat sandbox holds that operator's sign-in under the
service slug. It holds the sign-in the way it holds a listed field. An operator
with no sign-in gets no variable.

Do not ask the framework to infer domain side effects from agent prose.
The prompt or a subsequent explicit step owns those actions.

### Give an instruction its skills

An instruction that needs skills lists them by name. An admin adds skills in
**Settings → Skills**, from a GitHub repository or a folder
([Skills](configuration.md#skills)):

```python
class NightWatch(App):
    name = "night_watch"

    audit_site = Instruction(
        prompt="night_watch/audit_site.md",
        contract=AuditOutput,
        skills=("seo-audit",),
    )
```

The sandbox of each `audit_site` call holds exactly the listed skills. It does
not hold the skills that the workspace names with `get_skills(subject)`. An
empty tuple gives the call no skill. An instruction that sets no `skills` gets
each enabled skill that the workspace names, or each enabled skill when the
workspace names none. A skill that an admin enables later then reaches the
call.

If a listed skill is not added, or is disabled, the call fails before its box
starts. The failure names each such skill. `druks doctor` names each
instruction that lists a skill that is not added. A call that runs as a saved
agent gets the skills of the agent.

### Give an agent one more turn

An app can hook an instruction in `hooks.py`. Decorate a function with the
instruction's `after_agent`:

```python
# hooks.py
from druks.workspaces import RepoWorkspace

from .app import NightWatch


@NightWatch.write_report.after_agent
async def review(*, prompt: str, workspace: RepoWorkspace) -> str | None:
    finding = await NightWatch.critic(diff=await workspace.get_diff(), task=prompt)
    return finding.instruction
```

To hook another app's instruction, name it with `Instruction.get`, so that
neither app imports the other:

```python
from druks.workflows import Instruction

implementer = Instruction.get("software_factory.implement")


@implementer.after_agent
async def review(*, prompt: str, workspace: RepoWorkspace) -> str | None:
    ...
```

Druks calls the hook when the agent ends its turn, before Druks takes the
agent's output. The hook gets the rendered prompt and the workspace that the
agent runs in. If the hook returns text, the agent gets the text as one more
turn in the same session. The agent's next result is then the result of the
call. If the hook returns `None` or an empty string, the turn ends.

A call gets one round. Druks asks once. The next end of turn is final. The hooks
of one instruction run in registration order. Druks joins their texts.

`Instruction.get` first loads the class of the app that owns the id. `hooks.py` can then
name an instruction of an app that Druks did not load yet. An unknown id
raises `ObjectNotFound`.

A hook runs inside the step of the hooked call. An instruction that a hook
calls records its own call and artifact. It gets its own sandbox, because the
hooked agent still holds its sandbox.

Recovery reuses a completed hooked call.
An interrupted one runs again with its hooks. A hook that raises makes the
hooked call fail. The run time of a hook counts against the timeout of the
hooked call.

`RepoWorkspace.get_diff()` returns the change of the checkout since it left the
default branch: commits, uncommitted edits, and untracked files. It reads the
checkout as it is, without a clone. A changed binary file reads "Binary files
differ". `get_diff(binary=True)` includes its content, so that `git apply` can
apply the diff to another checkout.

Each harness gives the agent the text in its own way:

| Harness | The agent ends its turn when | The agent gets the text as |
| --- | --- | --- |
| Claude Code | it records its result | the reason that Druks refuses that result |
| Codex | it stops | a message from a Stop hook |
| pi | it calls `submit_result` | the answer of `submit_result` |
| OpenCode | its message completes | the next message in the session |

## Answer WhatsApp with a Bot

A Bot answers the connections that an operator links to your app, such as a
WhatsApp number. It is not an instruction. It has no contract. No workflow
awaits it.

Each person who writes gets their own [chat conversation](chat.md#whatsapp). The
Bot acts only through the app routes that you tag `bot`.

An app's number is public. It answers anyone who writes.
One person is the number's admin. Only Chat's number is private. See
[WhatsApp](chat.md#whatsapp).

Declare the Bot as the `bot` attribute of the app class. An app has one Bot:

```python
from druks.chat import Bot
from druks.apps import App


class Helpdesk(App):
    name = "helpdesk"

    bot = Bot(
        prompt="helpdesk/bot.md",
        user_tools=("get_ticket", "request_access"),
        admin_tools=("list_requests",),
    )
```

- `prompt` names a template, like an instruction's prompt. Druks renders it with
  `source` and `thread_id`. Druks gives the result to the agent as its system
  prompt.
- `user_tools` are the tools of each person who writes to the connection.
- `admin_tools` are the tools of the number's admin. The admin also gets
  Druks's admin prompt, `get_gate`, `answer_gate`, `chat_resume_conversation`,
  and the [reminder](chat.md#reminders) tools.

`source` is the conversation's source, `web` or `whatsapp`. `thread_id` names the
WhatsApp group of a group conversation. It is empty in a direct chat.

At the end of the system prompt, Druks adds one paragraph. That paragraph explains
the `[Internal: …]` messages that Druks writes to the agent. In a group, Druks
first adds a paragraph that tells the agent to read the group with
`chat_read_thread`. Druks also gives the agent that tool and `chat_read_file`.

Each name is the `operation_id` of one of the app's routes tagged `bot`. Druks
refuses to start when an app declares a Bot under another attribute name, or
when a name matches no such route. The Bot's agent has no shell, file, or web
tools.

Tag a route with `bot` to make it a tool for the Bot. The rules for `agent`
routes apply: an explicit `operation_id`, a docstring, and the app name as the
tool prefix. A `bot` route is never in the Druks toolkit of an operator's
agent. Tag a route with both `agent` and `bot` to put it in both.

A bot tool takes the person who writes as `user: BotUser`:

```python
from typing import Annotated

from fastapi import APIRouter, Body

from druks.chat import BotUser

from .workflows import GrantAccess

router = APIRouter(prefix="/access")


@router.post("", tags=["bot"], operation_id="request_access")
async def request_access(system: Annotated[str, Body(embed=True)], user: BotUser) -> str:
    """Ask an admin to approve access to a system for the person writing."""
    return await GrantAccess.dispatch(system=system, user_id=user.id)
```

| Field | Value |
| --- | --- |
| `id` | The person's id on the channel, such as a WhatsApp id or a caller's number. It is always set. |
| `name` | The person's name, or empty when the channel does not have it. |
| `phone` | The person's phone number, or empty when the channel does not have it. |
| `source` | The channel of the conversation, such as `whatsapp` or `call`. |

Druks fills `user` from the conversation that the tool call came from. `user`
then never appears in the tool's input schema. A route that takes `BotUser`
refuses a call from outside a conversation.

A run that a bot tool starts remembers its conversation. Ask for approval with
an in-app question, `self.review()`. Druks then asks the number's admin in the
admin's own chat. Only that admin can answer.

When the run ends, Druks tells the
conversation its result or its failure, whether or not the run waited. The Bot
then tells the person. A run that returns nothing, such as a review that posts
itself, tells the conversation that it ended. A cancelled run tells nothing.

To withdraw a request that waits, cancel it in a bot tool:
`await GrantAccess.cancel(request)`. A subject has one active run for each
workflow. Cancel a request before you start a changed one.

The Bot has a row in the app's **Settings → Bots** under the id `<app>.bot`.
Its harness, model, billing, effort, and timeout resolve like an instruction's.
The timeout is the longest that one turn can run. `timeout=` on the Bot declares
its default. The harness must have a chat adapter, as for Chat: Claude Code,
Codex, or OpenCode.

## Customize the workspace

Every agent call uses a `Workspace` around a Drukbox sandbox.
`Workflow.workspace_class` names the kind. A workflow about a GitHub repository
declares `RepoWorkspace` and nothing else:

```python
from druks.workspaces import RepoWorkspace


class Sweep(Workflow):
    subject = Repository
    workspace_class = RepoWorkspace
```

The subject names what to clone. `repo` is the repository as `owner/name`.
`ref` is the commit or branch to clone, or `None` for the default branch. A
column, a property, or a class attribute can supply each value:

```python
class Repository(StoredSubject):
    repo: Mapped[str]
    ref = None


class Check(StoredSubject):
    repo: Mapped[str]
    head_sha: Mapped[str]

    @property
    def ref(self) -> str:
        return self.head_sha
```

Before every agent call, Druks clones that ref into `workspace.repo_path`.
Prompts read `{{ workspace.repo_path }}`. The sandbox holds a placeholder for
its GitHub token in `GH_TOKEN`.

Drukbox configures git and `gh` to use it. The Drukbox secrets proxy replaces the
placeholder with a token that Druks mints on demand. A long run then never
lasts longer than its token. The clone is idempotent. A warm host keeps its
working tree. A bare host that replaces it gets the working tree again.

Every workspace holds the run's `subject`. The sandbox's GitHub token covers only
its repository. To let the agent clone other repositories, override
`get_secrets(subject)`. Name the other repositories after the subject's
repository in the secret's `resources`. The token also gives access to each one
that the same App installation covers.

The sandbox's GitHub token comes from a connected service of the appliance.
`RepoWorkspace` names the operator App, `Github`. An app that acts as another
identity declares its own service in its `services` module. That service is a
subclass with its own connect card. The app names it on its workspace:

```python
from pydantic import BaseModel, Field, SecretStr

from druks.core.services import Github
from druks.workspaces import RepoWorkspace


class GithubReviewer(Github):
    required = False

    class Settings(BaseModel):
        app_id: str = Field(title="App ID")
        private_key: SecretStr = Field(title="Private key (PEM)")


class ReviewWorkspace(RepoWorkspace):
    github = GithubReviewer
```

The operator connects the service in **Settings → Connections → Services**. The
sandbox's identity stores the service and the repos. The issuer reads only
those. A request then cannot select another repo or identity.

A workspace defines the box from the subject alone, before the box
exists. It does so through `get_secrets(subject)`, `get_mcp_servers(subject)`,
and `get_skills(subject)`. `get_skills(subject)` names the skills that the box
gets beside the enabled catalog. An instruction that
[lists its skills](#give-an-instruction-its-skills) does not get them.

`prepare()` readies the box when the box runs:
read rows, call a service, upload a file, write a wrapper, run a command on
`self.host`. Each read and write there is a unit of work of its own. The box
then holds no database connection through the run. Override
`get_agent_run_kwargs()` to grant directories. Override `get_env()` to set the
environment variables that every agent call gets:

```python
class DeployWorkspace(RepoWorkspace):
    async def prepare(self) -> None:
        await super().prepare()
        deployment = await Deployment.get(id=self.subject.deployment_id)
        await self.host.write_secret(remote="deploy-token", secret=deployment.token)
        await self.host.upload_file(local=DEPLOY_SCRIPT, remote="deploy.sh")
```

Override `get_secrets(subject)` to give the sandbox a secret of its own:

```python
from druks.sandbox import SandboxSecret
from druks.workspaces import Workspace

from .services import BillingApi


class InvoiceWorkspace(Workspace):
    @classmethod
    async def get_secrets(cls, subject) -> list[SandboxSecret]:
        return [
            SandboxSecret(
                name="billing_token",
                secret_id=(await BillingApi.get()).id,
                host="api.billing.example",
            )
        ]
```

The secret names the vault row that the issuer answers from. With a `host`, it
is a custom entry. The sandbox holds a placeholder in `BILLING_TOKEN`, the name
in upper case. The secrets proxy puts the value in a request header only for
that host. A header row supplies its own header. The proxy sends any other row as
`Authorization: Bearer <token>`.

An entry for `github.com` is Drukbox's GitHub
service under any name: `GH_TOKEN`, with git and `gh` configured. Without a `host`,
the name is a Drukbox catalog entry. Drukbox sets its variable and hosts.
`resources` tells the issuer what the one token covers, such as repos. Druks
reads the secrets before the sandbox exists. Read them from the subject alone.

A vault row with one secret issues it under any name. For the secret of a
service that does not depend on the subject,
[list it on the instruction](#give-an-instruction-a-service-secret) instead.

Override `get_mcp_servers(subject)` to give the sandbox an MCP server with its
own vault row:

```python
from druks.sandbox import SandboxMcpServer


class BuildWorkspace(RepoWorkspace):
    @classmethod
    async def get_mcp_servers(cls, subject) -> tuple[SandboxMcpServer, ...]:
        actor = await get_review_actor()
        return (
            SandboxMcpServer(
                name="github",
                url="https://api.githubcopilot.com/mcp/",
                secret_id=(await actor.service.get()).id,
                resources=(subject.repo,),
            ),
        )
```

The server names the vault row that the issuer answers from and what the token
covers: here a connected GitHub service and its repo. Druks binds the server's
host and the variable `MCP_GITHUB_TOKEN` to the entry when it creates the
sandbox. The harness configuration names the variable. The sandbox never holds
the token.

A workspace server owns its name. Druks does not deliver a registry
server with the same name. `Workspace.get_all_mcp_servers(subject, account_id)`
returns the harness shapes and the secret refs for every MCP server of a
sandbox: the workspace's servers and the enabled registry servers. With
`services=`, it returns only the registry servers that the list names. Druks
passes the list of a saved agent. An instruction that declares
`include_mcp=False` gets none of them.

A workflow runs one command in a VM of its workspace with `exec`. The VM comes
from the workflow's sandbox template and holds the workspace's secrets. The
command runs in the workspace's working directory, the clone for a
`RepoWorkspace`. Druks releases the VM after the command. Call `exec` from
`run()` or inside a `@step`:

```python
class Lint(Workflow):
    subject = Repository
    sandbox = Sandbox(setup="sandboxes/lint.sh")
    workspace_class = RepoWorkspace

    async def run(self) -> None:
        result = await self.exec(["ruff", "check", "."], timeout=300)
        if result.returncode:
            raise FatalError(result.stdout)
```

The result is a `subprocess.CompletedProcess`: `returncode`, `stdout`, and `stderr`.

`stdin` gives the command a text, which the command reads to its end:

```python
result = await self.exec(["python3", "tally.py"], stdin=json.dumps({"rows": rows}))
```

With no `stdin`, the command reads an empty input.

`secrets` gives the VM service secrets for this command, beside the secrets of
the workspace. The VM gets them, and the facts of their cards, as
[an instruction does](#give-an-instruction-a-service-secret):

```python
result = await self.exec(["./deploy.sh"], secrets=(Cloudflare.fields.api_token,))
```

Keep durable state outside the VM. A workflow can set
`steps_reuse_sandbox = True` to retain one host across a segment. Druks releases
the host at a gate, during a `sleep`, and when the workflow ends. It rotates the
host near the end of its lease, and when the next agent call needs other secret
entries.

### Borrow a browser session

Declare required logins on the app class. The attribute name and the app name form
the session identity. The sessions pane asks the operator to sign in:

```python
from druks.apps import App
from druks.browser import BrowserSession


class FieldNotes(App):
    name = "field_notes"
    atlas = BrowserSession(site="atlas.example", persist=True)
```

A workflow borrows the signed-in browser as a Playwright handle. The app
declares Playwright as its dependency. Druks owns the browser container and its
lifecycle. The browser starts in a container on the Druks host. It stops with
the block. Druks exports and stores a ``persist`` session before the stop:

```python
async with FieldNotes.atlas.playwright() as browser:
    page = await browser.new_page()
    await page.goto("https://atlas.example/species")
```

``playwright()`` yields the signed-in browser context. Pages that you open in
this context use the session. ``FieldNotes.atlas.cdp()`` borrows the same browser
and yields the raw CDP URL. Use this URL with a test suite, a raw CDP client, or
a custom wrapper.

``pinchtab()`` borrows the same browser through a PinchTab bridge. The app needs
no other dependency:

```python
async with FieldNotes.atlas.pinchtab() as browser:
    await browser.navigate("https://atlas.example/species")
    title = await browser.evaluate("document.title")
```

The client has five methods: ``navigate``, ``evaluate``, ``snapshot``, ``text``,
and ``action``. They work in one tab, which the first ``navigate`` opens.
``evaluate`` returns the JSON value of the expression and waits for a promise.
``action`` takes a PinchTab action, for example ``action("click", ref="e5")``.
``snapshot`` supplies the refs.

If the browser refuses a command, the method
raises ``BrowserCommandError``. Druks starts the bridge beside Chrome and stops
it with the block. The bridge opens only the session's site and its subdomains.
It disables its cookie commands.

``read_only=True`` makes every borrow refuse each request that is not a GET, in
the browser. The rule covers every tab, popup, worker, and service worker. The
rule does not cover a shared worker. A read-only browser then has no shared
worker. The rule does not affect the login window. The operator can still sign
in.

``persist=True`` writes rotated state after each borrow. Use it for sites that
expire an unused login. ``headless=True`` is an optional optimization for sites
that do not fingerprint headless browsers.

``anonymous=True`` declares a session that needs no login. A borrow opens a
browser with an empty profile. The operator does not sign in.

Use this option
for a public target or app-owned credentials. These credentials can be an
identity header or a token in the URL. An anonymous session stores no state.
Thus, ``persist=True`` with it fails during class definition.

If a borrowed browser returns to the login page, raise
``BrowserSessionSignedOutError`` from ``druks.browser``. Druks marks the session
as stale. The sessions pane shows this state and stops new borrows. The run
fails with the same reason. After the operator signs in again, the next
scheduled run can proceed.

Provider selection is an operator concern. App workspace code targets the
Druks sandbox contract, not `exe`, AWS, or Docker directly.

### Give an instruction a browser session

An instruction can drive a browser session. Name the session and the client:

```python
from druks.workflows import Instruction, InstructionOutput
from druks.apps import App
from druks.browser import BrowserClient, BrowserSession


class Balance(InstructionOutput):
    amount_due: str
    due_date: str


class Payables(App):
    name = "payables"
    supplier = BrowserSession(site="supplier.example", read_only=True)

    read_balance = Instruction(
        prompt="payables/read_balance.md",
        contract=Balance,
        browser=supplier,
        browser_client=BrowserClient.PINCHTAB,
        include_plugins=False,
        include_mcp=False,
    )
```

The prompt names the page and the tools:

```markdown
Open https://supplier.example/account with browser_navigate. Read what the
account owes and when it is due. browser_snapshot reads the page.
browser_evaluate runs JavaScript in it. Only read. Never submit a form.
```

A workflow calls it like any other instruction: `await Payables.read_balance()`.

Druks borrows the session inside each call and starts PinchTab beside Chrome.
The call's sandbox gets one MCP server, `browser`, with five tools:
`browser_navigate`, `browser_evaluate`, `browser_snapshot`, `browser_text`, and
`browser_action`. They work in one tab, which the first `browser_navigate`
opens. `browser_action` takes a PinchTab action, for example `click` with a
`ref` from `browser_snapshot`.

Each tool runs in Druks against the call's browser. The sandbox has no access to
the browser, its debugger port, its profile, or the bridge's network log.

The key of the server allows the five tools and nothing else. Druks mints
it for the call. It revokes the key when the call ends, fails, or times out, and
when a person cancels the call. It then releases the browser.

The `browser` server comes beside the plugins and MCP servers that the
instruction declares. A site that the operator does not run can try to control the
agent through its pages. Declare `include_plugins=False` and `include_mcp=False`
for such a site.

Each call of an instruction with `browser=` gets its own sandbox, even in a
workflow that sets `steps_reuse_sandbox = True`. A replay of a completed call
starts no browser. An interrupted call borrows the browser again. The call gets
prompt context only. Druks opens no page for it. `BrowserClient.PINCHTAB` is the
only client that an instruction can use.

### Give an instruction a rig

A rig is a second, bigger box. An agent asks for it when it must run a heavy command,
such as a test suite. The agent's own box keeps the same size for every workflow. The
workspace says which rig a subject has. The instruction says that its agent can ask for
it:

```python
from druks.apps import App
from druks.sandbox import Sandbox
from druks.workflows import Instruction, InstructionOutput
from druks.workspaces import RepoWorkspace


class Fix(InstructionOutput):
    summary: str


class NightWatchWorkspace(RepoWorkspace):
    rig = Sandbox(setup="sandboxes/rig.sh", cpu=8, memory_gb=16)

    @classmethod
    async def get_rig(cls, subject):
        return cls.rig


class NightWatch(App):
    name = "night_watch"

    fix = Instruction(prompt="night_watch/fix.md", contract=Fix, allow_rig=True)
```

`get_rig` returns a `Sandbox`, or `None` for a subject with no rig. `setup`, `script`, and
`env` work as they do for a workflow's sandbox. Druks builds the image when a call with
`allow_rig=True` starts, once for each version of the script. `cpu` and `memory_gb` set
the size of the rig.

The call gets the tool `provision_rig`. Druks creates the rig when the agent calls the
tool, not before. A run has one rig at most. One call of a run can use it at a time.
Druks then binds the agent's box to the rig. The rig holds no work until the agent copies
it there. The prompt tells the agent when to use the rig, and what to start on it first:

```markdown
Call provision_rig. Start the database with `~/rig run 'docker compose up -d'`. Then run
the test suite with `~/rig run 'make test'`.
```

On its own box the agent has `ssh rig '<command>'` and three commands that copy work:

- `~/rig push` sends the repository to the rig, uncommitted and untracked files included.
- `~/rig pull` brings back the files that a command changed.
- `~/rig run '<command>'` pushes, runs the command on the rig, and pulls.

Ignored files stay where they are. Thus, the caches that a command builds stay on the
rig. On the rig, the repository is one commit at a detached `HEAD`, with no history and
no tags.

The rig holds none of the workspace's secrets. It can open no connection to the agent's
box. The agent can run any command on the rig. Thus, the prompt's list of commands is
advice. Druks removes the rig when the run waits at a gate or a sleep, and when the run
ends.

Both boxes download the pinned `tailcat` release from GitHub for the tunnel. The first
contact between them goes through Tailscale's public relays. A box thus needs outbound
internet access. It also needs `curl`, `git`, `jq`, and `ssh`, which the platform images
have.

## Wait for input

The gate fields form the reply schema. `name` fixes the durable gate identity.
This identity selects the receive channel and the `gate` value of the parked
run. You must declare it because the identity must survive a class rename:

```python
from typing import Literal

from druks.workflows import Gate, Workflow


class ApproveReport(Gate):
    name = "approve_report"
    action: Literal["approve", "revise", "cancel"]
    note: str = ""

    @classmethod
    async def on_wait(cls, workflow: Workflow) -> None:
        await notifier.report_ready(workflow.workflow_id)
```

Wait from `run_multistep()`:

```python
reply = await ApproveReport.wait(
    input_request={
        "presentation": "external",
        "label": "Review the night-watch report",
        "url": review_url,
    }
)
```

`on_wait()` is a checkpointed notification step. The workflow then parks
durably and releases its warm sandbox. The external system that owns the answer
resumes the workflow through the gate and its subject:

```python
await ApproveReport.answer(
    repository,
    workflow=Sweep,
    action="approve",
    note="Ship it.",
)
```

`answer()` resolves the workflow's subject run that waits on the gate. It raises
if no such run exists. It also raises when the gate already has an answer or
timed out. A subject can have runs from several workflows. The workflow and
the gate identify the applicable run.

For a subject-backed decision inside the Druks dashboard, use:

```python
reply = await self.review(questions=report.questions, context=review_context)
```

It offers `approve` and `request_changes`. Druks shows the optional `context`
next to the review. The context is text, or a list of `druks.ui` blocks:

```python
reply = await self.review(
    context=[
        ui.Facts([ui.Fact("Peers", len(report.peers)), ui.Fact("Stale", report.stale)]),
        ui.Table(
            columns=[ui.TableColumn("Peer"), ui.TableColumn("Answers", align="end")],
            rows=[ui.TableRow([peer.name, peer.answers]) for peer in report.peers],
        ),
    ]
)
```

The dashboard draws the blocks as a page draws them. Slack draws some blocks of
an approval with its own blocks. These are the facts, metrics, dividers, links,
tables, charts, progress steps, timelines, images, image galleries, cards,
sections, columns, and stacks. Slack shows the other blocks as their
[text forms](druks-ui.md#text-forms). See
[Approvals in Slack](druks-ui.md#approvals-in-slack).

An `Action` or a `Form` in the blocks names the app's own writes. At the top of
the blocks, Slack draws an input for each of its fields and a button for each of
its actions. A form's `extra_actions` are more buttons that send the same
fields. An action with no fields alone in a cell of a table is a button too. The
table must be at the top of the blocks and select no rows.

A click runs the operation through its route, as the person who clicks. The
click sends the answers in the inputs of its block. Slack uses the `label` and
the `confirm` of the action. `tone`, `refresh`, and `link` have no effect there.

Any other action, and a form with `submit="change"`, shows in Slack as its
label, linked to the run's page. The person runs it there as on a page. See
[Actions in Slack](druks-ui.md#actions-in-slack).

`review` refuses a `SecretField`, an `UploadField`, or a `MultiUploadField`
anywhere in the blocks, because a chat message holds no secret input and no file
input. The operator also acts through a `GateControls`. It has no text form.
`review` thus refuses it anywhere in the blocks. An agent's tools send no action.

The `context` of a gate's in-app ask obeys the same rules. A `SubjectStatus` in
the blocks shows where the work stands each time Druks reads the ask. The ask
that Druks stores holds no status.

Text that is not blank, or a list of one or more blocks, guides the next pass.
With this context, `request_changes` does not require answers or a note. Authors
must treat that response as another pass. They must include the context.

A subjectless workflow cannot use in-app review. A subjectless custom gate must
override `on_wait()` to show the wait. Without this override, nobody sees the
wait. Druks then raises an error and does not park the run.

Every gate's reply, a review's and `YesNo`'s included, carries `answered_by`: the
username of the account that answered in Druks. The admin of a
[public number](chat.md#link-a-number) answers as the number's bot admin account,
whose username names no person. `answered_by` is empty when no account answered:

- an answer from outside Druks
- a link in a notification
- a click in Slack by a person whose Slack account is not linked

Only Druks sets it. `answer()` refuses `answered_by`.

To make one person decide, name the username of their account as `approver`. An
app usually reads it from its [settings](#app-settings-and-checks), in a step:

```python
@step
async def get_approver(self) -> str:
    return (await Deploys.settings()).approver
```

```python
reply = await self.review(context=plan, approver=await self.get_approver())
```

Only that account can answer. Druks sends it the
[Run waits for an answer](configuration.md#notifications) notification, and
refuses an answer from every other account, admins included. A chat of another
account that started the workflow gets no buttons. See
[Agent access](chat.md#agent-access). The workflow fails before it waits when no
account has the username, or when the account cannot use the app.

For a yes or no decision, wait on the built-in `YesNo` gate:

```python
from druks.workflows import YesNo

reply = await YesNo.wait(input_request={"presentation": "in_app", "label": "Keep this quote?"})
if reply.action == "yes":
    ...
```

The in-app ask of a gate names an approver with its `approver` key.

Raise `FatalError` for a deliberate domain stop. If readers need a stable
machine failure code, subclass it. Set `code` on the subclass. Unexpected
exceptions make the run fail. Druks raises them again to DBOS.

Stop this workflow's active execution for a subject through the workflow class:

```python
await Sweep.cancel(repository)
```

The workflow class supplies its kind. The caller does not find or handle the
internal timeline row. A cancel request with no active run has no effect. Thus,
a redelivered webhook stays idempotent.

## Wait on an event

A gate waits for a person. To wait for a machine, for example a review from a
bot or the checks on a commit, wait on a topic:

```python
review = await self.wait("review.completed", label="Waiting for the review")
```

The run stays running. The run page shows the label. Druks sends no
notification and keeps the warm sandbox. When the wait is longer than
`ttl_seconds`, the workflow fails with `WaitTimeout`. Without `ttl_seconds`,
the limit is 14 days, as for a gate.

A subscriber answers the wait through the workflow class and the subject. The
facts that it sends are the result of `wait()`:

```python
@subscribe(WorkflowEvent.FINISHED, workflow=PullRequestReview)
async def finished_review_answers_the_build(*, subject: PullRequest, result: dict, **_: object) -> None:
    if item := await WorkItem.get_for_pr(repo=subject.repo, pr_number=subject.number):
        await Build.answer(item, "review.completed", **result)
```

`answer()` goes only to a run that waits on that topic. Other runs get nothing.

A wait can also fail. If the work that the run waits for fails, answer with
`failure`. The wait raises `WaitFailed` with the topic and the reason. The run
fails with it:

```python
@subscribe(WorkflowEvent.FAILED, workflow=PullRequestReview)
async def failed_review_fails_the_build(*, subject: PullRequest, failure: str, **_: object) -> None:
    if item := await WorkItem.get_for_pr(repo=subject.repo, pr_number=subject.number):
        await Build.answer(item, "review.completed", failure=failure)
```

To look again later rather than wait for an answer, sleep:

```python
await self.sleep(60, label="Waiting to look again", until="source.changed")
```

The run stays running and shows the label. The sleep releases the warm sandbox,
as a gate park does. The next agent call boots a new one. The sleep ends after
the given seconds, or earlier when `answer()` arrives on `until`. It returns
whether an answer ended it. It never fails.

## Report status

A workflow can show where it stands while it runs. Call `report` with a list of
`druks.ui` blocks each time the status changes:

```python
from druks import ui

await self.report(
    [
        ui.Progress(
            "Build",
            steps=[
                ui.ProgressStep(label="Plan", status=ui.StatusValue("done", tone="success")),
                ui.ProgressStep(label="Code", status=ui.StatusValue("writing", tone="active")),
            ],
        )
    ]
)
```

Each call replaces the status. The status is one notification with the reason
`run.status`, which keeps the blocks and their
[text form](druks-ui.md#text-forms). Every block must have a text form.
`report` thus raises `NoTextFormError` for a `Form`, an `Action`, or a
`GateControls` anywhere in the blocks, before it saves anything.

`report` is a checkpoint. A replay reports nothing again and sends nothing
again. Druks does not send a message exactly once. When a worker stops after
Slack took a post and before Druks recorded it, the send runs again. It can then
post the message a second time.

### Where the status goes

- A workflow that a Slack chat started shows its status in the thread or the
  direct message of that chat.
- A workflow that a web chat started shows its status in that conversation on the
  Chat page, at the place where the workflow started. Each report replaces the
  status there. The status stays after the workflow ends or fails. The page
  reads the status again every two seconds. A workflow that does not report shows
  only a line below the messages while it is active. See
  [Read replies and tool calls](chat.md#read-replies-and-tool-calls).
- A workflow that no chat started shows its status where its account's
  notifications go. That is the Slack channel that its account chose, else the
  account's direct message. See [Notifications](configuration.md#notifications).
- A web chat keeps the status in Druks. So does a chat on a channel that cannot
  edit a message, such as WhatsApp. So does an account with no Slack channel and
  no linked Slack account. Druks sends no message. It does not send the status of
  a chat to the account instead.

The first report posts the message. Each later report edits it. The bell in the
dashboard does not show a status, because the workflow changes it in place.

### How Druks sends the edits

Druks sends the status a few seconds after its last change. Druks thus sends
changes that come close together in one edit. It always sends the last change.
While a status changes continuously, Druks sends it every few seconds.

When a post or an edit fails, Druks tries it again. Its failure never makes the
workflow fail. When no tries are left, the status records the failure. The next
report sends the newest status. It posts the message when no earlier post
arrived at Slack. It edits the message when one did.

### Waits and the end

The status keeps your report as you wrote it. While the workflow runs, the
message shows that report and nothing more. When the workflow waits or ends,
Druks draws the message again and adds where the workflow stands:

- When the workflow parks on a gate, a callout at the end of the message says
  what it waits for. An example is "Waiting for an answer: Review". A gate that
  waits with no ask gives "Waiting for an answer.". Each `ProgressStep` whose
  status has the tone `active`, at any depth, shows "waiting" and keeps its tone.
- When the workflow continues, the message shows your report again, with your
  own words for each step and no callout.
- When the workflow finishes or fails, or a person cancels it, Druks edits the
  message one last time. The callout says "Finished.", "Failed.", or
  "Cancelled.". Each step that is still in progress shows that end, with a tone
  that is not `active`. A step that settled keeps its status.

When a person retries a workflow that failed, it keeps the message. The message
shows the last report again, as you wrote it, until the workflow reports, waits,
or ends.

An approval stays a message of its own, with its buttons. An answer to the
approval, or its close, edits only the message of the approval.

The final status is in addition to what Druks already sends when a workflow
ends. Druks still tells the chat that started the workflow its result, its
failure, or its cancel. It still tells the account when a workflow that no chat
started fails.

## Give runs a subject read-side

A subject is what your runs are about, such as a repository, a work item, or a
pull request. It is always a class. The workflow names it:

```python
class Sweep(Workflow):
    subject = Repository
```

This declaration lets Druks show subject history and available actions before a
run exists. `start()`, `cancel()`, and `Gate.answer()` enforce the declaration.
A workflow with a subject starts with an instance of that class. A workflow
without a subject passes `subject=None`.

When the subject is a row that you keep, list, edit, and show fields from,
subclass `StoredSubject` instead of `Model`. The class name is the subject type:
`Repository` becomes `repository`. A class that sets `subject_type` in its body
keeps that name instead.

```python
from druks.db import StoredSubject
from sqlalchemy.orm import Mapped


class Repository(StoredSubject):
    full_name: Mapped[str]

    def __str__(self) -> str:
        return self.full_name
```

A subject's `__str__` is its name on runs, the Activity feed, and its board. The
default is its type and id, such as `repository 7`. Its type and id identify
it. The name then can be the same as the name of another subject.

Druks supplies the rest: the
table `night_watch_repository`, an `id`, `created_at` and `updated_at`,
`create()`, `save()`, and `delete()`. It also supplies a board of the newest
hundred rows by `updated_at`, or in the class's declared ordering. When each
row belongs to one account, map that account as `owner_id`, and the board lists
only the rows of the caller:

```python
    owner_id: Mapped[str] = mapped_column(ForeignKey("accounts.id"))
```

To select other rows, override `list_summaries()`.

If you keep no row for a subject, subclass `Subject`. The platform requires only
an identity. The ID is the full record and its name:

```python
from druks.workflows import Subject, SubjectSummary


class PullRequest(Subject):
    @classmethod
    async def list_summaries(cls, account_id: str | None) -> list[SubjectSummary]:
        return [pull_request.get_summary() for pull_request in await cls.list_open()]
```

Each ID names one of these subjects. A detail read then always answers.

Override `get_or_none(id)` to reject an invalid shape. For example,
`owner/repo#7` is a pull request. `nonsense` returns a 404.
`await PullRequest.get(id=subject_id)` raises `ObjectNotFound` for it, the same
as `Model.get`. Code that already has the parts builds the subject directly:
`PullRequest(id=f"{repo}#{number}")`.

An identity-only `Subject` that a workflow declares must implement
`list_summaries()`. A `StoredSubject` has a board by default. The board reads
the method and passes the caller. `account_id` is the signed-in account, or None
outside a request. If each operator has a separate board, use it to scope the
rows. If all operators share one board, ignore it.

A model method never reads request context. Druks validates the method at load.
If a `Subject` does not have it, the app does not load. The error names the app, the
subject, and the method.

Druks serves the same `/api/night_watch/repository` surface for both subject
types. This surface contains a board, detail pages, and a live stream. Druks
mounts it for each declared subject. Each response contains your summary, the run
status, the timeline, the agent calls, the artifacts, and the active question.
While a run starts or waits, the status also holds its phase.

A workflow can declare a subject from another app, such as Software Factory's
`PullRequest`. Your board then lists the subjects that your workflows keep open.
Your board, your home page, and the `ui.SubjectStatus` and `ui.GateControls` on
your pages read only your workflows' runs. A subject's detail page shows the runs
of every app. See [Where the work stands](druks-ui.md#where-the-work-stands).

Pass the subject instance to each component that requires one. This includes a
workflow start, a gate answer, or an event:

```python
await Sweep.start(subject=repository, repo=repository.full_name)
```

Inside the workflow, `self.subject` resolves through the declared class. It is
live, not a snapshot from the dispatch. A run can park on a gate for three days.
After resume, it reads the current row. If the row no longer exists, the subject
does not resolve.

Your app names domain outcomes. For example, a work item ships or an operator
cancels it. Druks owns the active run state. Read this state from the status:

```python
status = await repository.get_status()
if status.is_parked:
    ...
```

`status.is_parked` is true when a run stopped to ask a person something.
`status.kind` names the workflow of the current run. `status.gate`
names the question that the run stopped on. `status.phase` names the step of a
running run, such as `queued_for_vm`.

A subject that Druks did not run has no state. `status.state` and `status.run`
are both None. `await repository.get_status(workflow=Sweep)` narrows the read to
one workflow's runs. It answers the same way when the subject has no run of
that kind.

A page that lists subjects uses `get_statuses()` instead. It takes the ids and
returns one status for each id, in a single read:

```python
summaries = await Repository.list_summaries(account_id)
statuses = await Repository.get_statuses([summary.id for summary in summaries])
```

The platform's own board uses this read. A declared page that lists fifty rows
then costs one query rather than fifty.

`get_status()`, `get_statuses()`, and `list_open()` count the runs
of the workflows of the app that defines the subject. A run of another app on the
same subject does not show. On a subject from another app, pass your workflow:
`get_status(workflow=Sweep)` or `list_open(workflows=[Sweep])`.

A page needs neither read to show where the work stands.
`ui.SubjectStatus(repository)` takes the subject. Druks reads every status on
the page when it serves the page. See
[Where the work stands](druks-ui.md#where-the-work-stands).

## Activity facts and signals

Use [announcements](#announce-domain-events) for facts that the app owns.
Use an instruction output's `to_artifact()` and `to_event()` for a saved result.
Do not announce that same result again from a completion subscriber. Field Notes
records `gist.prepared` for each gist that its agent prepares. It announces
`note.gist_approved` when the operator approves a gist.

Druks records these workflow facts without app calls:

- Accepted work: a new subject run entered the queue. A deduplicated start adds
  no second row.
- Input requested: the workflow stopped at a gate. The record holds the gate and
  the request time for that round.
- Response received: the concrete gate validated a reply. This does not mean
  that the domain accepted the reply's proposal. The workflow decides that.
- Run finished: the run ended.
- Run failed: the run ended with a terminal failure. Routine running signals
  remain available to subscribers but do not enter Activity.
- Run cancelled: an operator cancelled the run through the cancel route. Domain
  cleanup that cancels a run records no row and announces no owner outcome.

An external owner can announce an outcome after the run stops. When the owner
reports that outcome, record it. Do not infer it from the run state.

Each Activity row keeps the subject's name as Druks recorded it. `start()` stores
`str(subject)` in the workflow attributes. Admission, transitions, workflow
announcements, output artifacts, and operator cancellation use that run's
recorded name. A rename during the run applies to the next run. A subject
announcement records the subject's name when it records the event.

Druks records `payload.run` and `payload.kind`. An announcement that names one
of them raises `WorkflowError`. A later rename or deletion does not change
history. Search matches a literal, case-insensitive part of the recorded key or
title. It does not search current subjects, failure text, or artifacts.

The feed exposes one `payload` dictionary with the stored fact names, including
app-owned facts. The envelope supplies `id`, `seq`, `at`, `topic`, `app`,
`subjectType`, `subjectId`, and `subjectKey`. The dashboard supplies readable
activity labels. For example, it shows `gist.prepared` as "Gist prepared". Keep
UI wording out of the event identity.

A gate request and its reply retain the same run, gate, and request-time
identity. A result retains its artifact identity. These references describe the
recorded occurrence even when the current subject, run, or file is unavailable.

React with filters rather than body guards:

```python
from druks.signals import subscribe
from druks.workflows import WorkflowEvent


@subscribe(WorkflowEvent.FINISHED, subject=Repository)
async def on_sweep_finished(*, subject: Repository, **_: object) -> None:
    await notify(subject.full_name)
```

`subject=Repository` selects each workflow for a repository. `workflow=Sweep`
selects one workflow and its declared subject. Do not use both filters together.
The subscriber body receives its subject with either filter.

Signals deliver at least one time. A subscriber exception propagates. Then the
webhook provider or DBOS retries the publication. Make each reaction idempotent.

## Receive webhooks

A webhook authenticates and normalizes provider input. It must publish a
domain-neutral signal rather than contain workflow policy:

```python
from fastapi.responses import JSONResponse

from druks.webhooks import Webhook, verify_hmac_sha256


class NightWatchWebhook(Webhook):
    provider = "night_watch"
    category = "events"
    events = {"report.approved": ["report_id", "approver"]}

    async def request_is_authentic(self) -> bool:
        verify_hmac_sha256(
            self.raw_body,
            self.request.headers.get("x-signature"),
            secret,
        )
        return True

    def get_action(self) -> str:
        return self.data["type"].replace(".", "_")

    async def on_report_approved(self) -> JSONResponse:
        await self.publish(
            "report.approved",
            report_id=self.data["report"]["id"],
            payload={"approver": self.data["approver"]},
        )
        return JSONResponse({"accepted": True})
```

Declare each event that the webhook publishes in `events`, with the names of its
fields. A field is a name that the webhook passes to `self.publish`, or a key of
`payload`. `self.publish` raises for an event that `events` does not hold, and for
an event whose fields are not the declared ones.
[`druks check manifest`](#check-a-manifest-file) reads the declared events to check
each `onEvent` of a manifest file, and each published event starts the workflows of
the files that name it ([A start by an event](#a-start-by-an-event)).

A delivery that is a person's request, such as a ticket's status change, names
that person. Override `get_actor_id()` to return the provider's id for the person.
The default returns `None`. That means that the delivery is no person's request.
Druks finds the account under the authority that
`Authentication.get_authority()` of the webhook's service returns. The
authority is where that service's people sign in.

While the handler runs, a run
that a subscriber starts runs as that person's account. A person with no Druks
account counts as a member of no team. A run of an app that a team lists then
does not start. A run of an open app starts as `account_id`, or else as the
default account. The app makes no lookup of the person and no access check.

The public path is `/_external/night_watch/events/`. Druks deduplicates a
delivery when the class supplies a delivery key. A handler that fails releases
the claim, so that the provider can retry.

### GitHub facts

The operator App's webhook publishes `pr.opened`, `pr.synchronized`,
`pr.edited`, and `pr.ready_for_review`, the App's own pull requests included.
Each carries `repo`, `pr_number`, and a `payload` with `branch`, `is_fork`,
`base_branch`, `head_sha`, `title`, `body`, `draft`, `author`, and
`author_can_write`. A fork can use any branch name. A subscriber that matches
on `branch` then filters with `payload__is_fork=False`.

A comment on a pull request or on a line of its diff publishes `pr.commented`
with `repo`, `pr_number`, and a `payload`. The payload holds `comment_id`,
`body`, `author`, `author_is_bot`, `author_can_write`, `actor_id`, and
`review_thread_id`. `review_thread_id` is the review comment that GitHub puts
replies under. It is `null` for a comment outside a review thread.

A comment on an issue publishes `ticket.commented` instead, one of the
[tracker events](#tracker-events). Both come from any sender, apps included.
Filter with `payload__author_is_bot=False` to get people only. The GitHub chat
channel answers both.

A completed check suite publishes `commit.check_suite_completed`. A commit
status publishes `commit.status_updated`. Each carries `repo` and a `payload`
with `head_sha` and `branches`, the branches that commit heads. The status fact
also carries `state` and `is_pending`, which is true while that state is
`pending`. A commit on a fork or a tag heads no branch.

`post_check_run` creates the named check run on the head commit, or updates the
one that the App already posted there. An annotation is GitHub's shape. The App
needs **Checks: Read and write**. See [Configuration](configuration.md#github).

```python
from druks.core.services import Github
from druks.signals import subscribe


@subscribe("pr.synchronized")
async def check_the_head(*, repo: str, payload: dict, **_: object) -> None:
    findings = await lint(repo, payload["head_sha"])
    github = await Github.get_client(repo)
    await github.post_check_run(
        repo,
        head_sha=payload["head_sha"],
        name="night-watch",
        status="completed",
        conclusion="failure" if findings else "success",
        title=f"{len(findings)} findings",
        summary="One annotation per finding.",
        annotations=[
            {
                "path": finding.path,
                "start_line": finding.line,
                "end_line": finding.line,
                "annotation_level": "failure",
                "message": finding.message,
            }
            for finding in findings
        ],
    )
```

`dispatch_workflow` starts an Actions workflow, named by its file, on a ref with
its inputs. It returns the id of the run it started. `get_workflow_run` reads
that run: its `status`, its `conclusion` when `status` is `completed`, and its
`html_url`. The App needs **Actions: Read and write**. An app thus dispatches
as the App and holds no token of its own.

```python
from druks.core.services import Github


async def deploy(environment: str) -> dict:
    github = await Github.get_client("acme/portal")
    run_id = await github.dispatch_workflow(
        "acme/portal", "deploy.yml", ref="main", inputs={"environment": environment}
    )
    return await github.get_workflow_run("acme/portal", run_id)
```

### Tracker events

Linear and GitHub tickets publish the same events. Each `payload` names its
tracker in `source`. Filter on it:

```python
from druks.signals import subscribe


@subscribe("ticket.created", payload__source="linear")
async def on_new_issue(*, payload: dict, **_: object) -> None:
    ...
```

| Event | Linear | GitHub |
| --- | --- | --- |
| `ticket.created` | someone creates an issue | someone opens an issue |
| `ticket.updated` | an issue's title, description, labels, or project changes | someone edits or reopens an issue |
| `ticket.commented` | someone comments on an issue | a comment on an issue, from any sender |
| `ticket.transitioned` | an issue's status changes | someone adds a label, through Software Factory's GitHub tracker |

Every `ticket.*` event carries the same ticket keys, whatever the tracker:
`source`, `ticket_id`, `identifier`, `title`, `url`, `project_name`, `labels`,
and `actor_id`. A key that the tracker sends no value for is `null`.
`identifier` is the ticket's name: `DRU-123` in Linear, `owner/repo#number` on
GitHub. It changes when a Linear issue moves to another team, or when someone
renames a GitHub repository. Store state under `ticket_id`, the tracker's own
id.

`actor_id` is whoever made the change. A payload carries the ticket as it
is after the change, not what changed. Read the ticket for its description or
body. A Linear update that also changes the status publishes only
`ticket.transitioned`.

| Event | Adds |
| --- | --- |
| `ticket.created`, `ticket.updated` | nothing |
| `ticket.commented` | `comment_id`, `body` |
| `ticket.transitioned` | `status`, `assignee_id`, `assignee_email`, `assignee_name` |

A key that only one tracker has is only in that tracker's events. Filter on
`source` before you read it. Every Linear event adds `team`, the team's id.

A Linear `ticket.commented` also adds `parent_id`. A Linear comment's payload has
no project or labels. `ticket.commented` from Linear then carries `null` for
both. A Linear comment on a project or a document publishes nothing.

On GitHub, `project_name` is the repository. A GitHub `ticket.commented` adds
`author`, `author_is_bot`, and `author_can_write`, as `pr.commented` has them.
Jira and Software Factory's own board publish `ticket.transitioned` too.

## Models and migrations

Models subclass `druks.db.Model`. Druks names the table for the app and the
class: `Report` in `night_watch` is the table `night_watch_report`. A class that
sets `__tablename__` keeps it. Every app table starts with `<name>_`:

```python
from sqlalchemy.orm import Mapped, mapped_column

from druks.db import Model


class Report(Model):
    id: Mapped[int] = mapped_column(primary_key=True)
    repo: Mapped[str] = mapped_column(unique=True)
    status: Mapped[str]
```

A model reads and writes by field:

```python
report = await Report.create(repo="acme/widgets", status="open")
report = await Report.get(id=report_id)
report = await Report.get_or_none(repo="acme/widgets")
reports = await Report.all()
open_reports = await Report.filter(status="open")
report.status = "closed"
await report.save()
await report.delete()
```

`get` raises `ObjectNotFound` on a miss. The API answers it with 404. A page
answers it with an empty state. A route or page that names a row by id then
never writes either answer.

`get_or_none` returns None instead. Both expect one row. Two rows raise
SQLAlchemy's `MultipleResultsFound`. Put a unique constraint on the fields that
they read.

`all` returns every row. `filter` returns
the rows that match every field that it gets. It needs at least one field. Both
return the rows in primary key order, or in the order that the class declares
on its class line, in Django's form:

```python
class Report(Model, ordering=("-created_at",)):
    ...
```

Druks reads a text value as its column's type. An id from a URL then
finds its row. For a read that needs a limit, a different order, or a filter
other than equality, write `select()`:

```python
reports = await db_session().scalars(
    select(Report).where(Report.status != "closed").order_by(Report.created_at).limit(20)
)
```

When a page names by id a row that does not exist, it shows an empty state.
The empty state links to its parent page, or to the app's landing page.

A `Mapped[datetime]` column stores UTC. A `Mapped[SomeStrEnum]` or
`Mapped[SomeLiteral]` column stores its value as text under a CHECK constraint of
the allowed values. A `Mapped[list]` or `Mapped[dict]` column is JSONB. A typed
one such as `Mapped[list[dict]]` names the type,
`mapped_column(JSONB)`. Encrypted columns come from
`druks.db.fields`: `EncryptedTextField` and `EncryptedJsonField`, with their
value types `Secret` and `SecretsMapping`.

Generate the app's revision after the model is importable:

```bash
uv run druks makemigrations night_watch -m "add reports"
uv run druks init-db
```

Druks scopes autogeneration to the tables that the app's package declares. It names
the revisions `night_watch_0001`, `night_watch_0002`, and so on. It writes the version to
`alembic_version_night_watch`. Never write a revision manually. The one change
that Alembic does not detect is a new member of an enum. That change needs one
`drop_constraint` and one `create_check_constraint`.

Druks supports Postgres 16 and newer. A model or revision uses only what 16
has. For example, do not use the SQL function `uuidv7()`, virtual generated
columns, or `RETURNING OLD/NEW`. Make a UUIDv7 in Python, as Druks does.

Query through `druks.db.db_session()` inside an HTTP request, a durable step, or
a workspace's `prepare()`. Outside those, `db_session()` raises. A workflow
body holds no session. Read inside a `@step`.

`await self.subject`, `start()`,
`dispatch()`, `cancel()`, and `answer()` open their own session. A row that a step
returns is detached. Load what the body reads from it inside that step.

An HTTP request is one transaction, which commits before Druks sends the
response. A step is not one transaction. Each read and each write in a step commits
on its own. A step then holds no database connection while it calls another
service or waits.

Writes that must commit together go in one `druks.db.atomic()`
block. They all commit at its end, or none does. The block holds its connection
until then. Keep calls to other services outside it:

```python
from druks.db import atomic


class Sweep(Workflow):
    @step
    async def scan(self, report_id: int) -> None:
        report = await Report.get(id=report_id)
        findings = await scanner.scan(report.repo)
        async with atomic():
            for text in findings:
                await Finding.create(report_id=report.id, text=text)
            report.status = "scanned"
            await report.save()
```

HTTP response models subclass `druks.schemas.Schema`, whose snake_case fields
serialize as camelCase. Request models are ordinary Pydantic models.
Druks mounts each router from a discovered `routes.py` under the app namespace.
It tags the router with the app name. A router declares only the prefix of its
resource:

```python
router = APIRouter(prefix="/reviews")
```

Your routes require authentication. The loader puts each router behind the
platform identity gate. The gate accepts a Bearer PAT or the signed-in session.
The gate blocks anonymous requests before your code. You do not implement
authentication. If a route uses account scope, read the caller:

```python
from druks.accounts import current_account_id

@router.get("/reviews")
def list_reviews() -> list[ReviewResponse]:
    return Review.list_for_account(current_account_id.get())
```

`Account` is a `Model`. Your rows relate to it with `relationship(Account)`.
`Account.get_or_none(id=...)` and `Account.filter(kind=AccountKind.OPERATOR)`
read other accounts, such as an assignee that a form submitted.
`Account.lookup(authority, subject)` returns the account that signed in as a
provider user, such as an assignee that an event names. Druks itself finds the
account of the person who asks.

Druks prefixes every operation id of an app with the app name. Write the bare
verb. For example, `operation_id="write_note"` in `field_notes` becomes
`field_notes_write_note` in the OpenAPI document. Startup refuses an id that
already starts with the app name. An `Action` names the bare id.

Tag a route with `agent` to create an MCP tool from it. Give the route an
explicit `operation_id`. The tool takes the prefixed name. The docstring
supplies the description.

A `GET` route is read-only. If a write is non-destructive, declare
`x-destructive: false`. If a write is idempotent, declare `x-idempotent: true`.
The safe defaults are destructive and non-idempotent.

A tool that is available only in some configurations guards its router with a
dependency. The dependency is an `async def` with no parameters. It reads the
setting or the connection. It raises `ToolNotAvailable` when the configuration
is not one of them.

Druks runs it on each list of the tools and on each call. Druks lists the tool only while the
dependency allows it. A call to the route gets the error. Startup refuses a
route with no `operation_id` or no docstring.

Druks uses two spellings. The spelling of a segment shows who owns it:

| | |
| --- | --- |
| `snake_case` | an identity that the platform serves, such as your app name or a subject type |
| `kebab-case` | a resource that you named, such as your route prefixes or your frontend paths |

Thus, `/api/software_factory/pull_request` is the subject board for pull request
review runs. `/api/software_factory/reviews` is the resource that your POST
creates. The platform matches `<subject_type>`, `transcripts`, `pages`, and
`uploads` before your routers.

A custom router cannot take a platform read,
including through a catch-all. Druks reserves `transcripts`, `pages`, and
`uploads`. A subject type or a router prefix that takes one makes the load fail.
Name the router for its resource to prevent a conflict.

## Declare a service

A service identity is the appliance registration at an external provider. A
deployment has one identity for each service string. The platform GitHub App is
the first service identity. OAuth grants are not service identities. The
platform stores them after an operator connection.

See [Connect provider accounts](#connect-provider-accounts-oauth).

An app serves a service's endpoints under `/api/<app>/services/<slug>/...`, where
the app mounts those routers like every other route.

Put a credential that only your app uses in its app settings.

Declare one class in `services.py`. The platform creates the connection card in
Settings. It validates and stores the submitted values. It encrypts
`SecretStr` fields and stores plain fields as identity facts. A field with a
default can stay empty on the card.

The platform also reports the state through `druks doctor`. The class name is
the identity. Druks derives the slug from it (`Gmail` → `gmail`,
`GoogleCalendar` → `google_calendar`) and derives the card heading from the
slug:

```python
from pydantic import BaseModel, Field, SecretStr

from druks.services import Service, ServiceConnectError, auth


class Gmail(Service):
    description = "The appliance's own OAuth client. Every mailbox authenticates against it."

    class Authentication(auth.Authentication):
        sign_in = auth.SignIn(
            authorization_endpoint="https://accounts.google.com/o/oauth2/v2/auth",
            token_endpoint="https://oauth2.googleapis.com/token",
        )
```

A service declares how it authenticates in a nested class named
`Authentication`. Druks finds that class by name, as it finds `Settings`. The
class names its ways as instances of the kinds in `druks.services.auth`, under
fixed names.

`api_key = auth.ApiKey()` is a pasted key. `jwt = auth.Jwt()` is an app's
private key. `oauth = auth.Oauth(...)` is the service's own OAuth app. The
operator installs it. Druks acts with the grant. `sign_in = auth.SignIn(...)` is
an OAuth client that people only sign in through.

A service declares `oauth` or `sign_in`, not both. Each kind owns its
credential: `api_key`, `private_key`, or `client_id` and `client_secret`. These
fields join the card after `Settings`, which holds the rest, such as a webhook
secret or the identifier of an account.

Druks acts as the service through `api_key`, `jwt`, or `oauth`. It holds one of
them at a time. A pasted key ends the app's grant. An install ends the key.
`Authentication` also carries what the provider does differently, as
classmethods. See [Connect provider accounts](#connect-provider-accounts-oauth).

The slug names the service's vault row and the connect wire. A class rename
changes the slug and the key of the card. The connected identity then has no
card. Set `slug = "gmail"` on the class to keep the old key.

Read it through the same class:

```python
(await Gmail.get()).secrets["client_secret"]
await Gmail.is_connected()
```

`Gmail.get()` raises `ServiceNotConnectedError` when nobody connected the
service.

An optional `verify` classmethod checks the pasted values with the live provider
before anything replaces the current identity. It returns extra identity facts to
store. It raises `ServiceConnectError` with a message that is safe to show. The
platform never echoes what the operator pasted:

```python
@classmethod
async def verify(cls, settings: Settings) -> dict:
    if await probe(settings):
        return {}
    raise ServiceConnectError(
        "The provider did not accept these credentials. Check them and paste them again."
    )
```

If the appliance is healthy without the service, set `required = False` on the
class. Doctor then reports a note, not an error that asks for setup.

The card renders `description` as Markdown. The description can then link to a
setup guide.

Name the service for the integration that your app uses (`Gmail`), not for the
provider (`Google`). A second integration on the same provider declares its own
service. The operator decides whether each card uses a shared or narrow
registration. This choice controls the scope and the effect of a credential problem.

If the provider runs an MCP server that the service's identity also signs in to,
set `mcp_host` to the host of that server. An OAuth MCP server at that host then
uses the service's credential.

If the service has OAuth endpoints, each account
uses its own sign-in at the service, with no second consent. If not, the
default account sends the service's pasted login. Every other account connects
its own grant. Override `Authentication.get_authorization` to make the
`Authorization` value from the connected row:

```python
class Acme(Service):
    mcp_host = "mcp.acme.example"

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

        @classmethod
        def get_authorization(cls, login) -> str:
            return f"Bearer {login.secrets['api_key']}"
```

### Resources at a provider

A resource is an item that an app keeps at a provider, for example a Cloudflare
Worker. Each resource has its own token.

A resource class does only what the token of the resource cannot do. It has four
steps: `create`, `update`, `delete`, and `get_token`. Druks refuses a resource
class with other public methods. An app makes all other calls to the provider with
`get_token()` and the SDK of the provider.

Declare each resource class inside its service class, as you declare `Settings`.
Write the steps that Druks uses with pasted credentials:

```python
from hashlib import sha256

from druks.services import Resource, Service


class Cloudflare(Service):
    host = "api.cloudflare.com"

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    class Workers(Resource):
        def __init__(self, key: str) -> None:
            super().__init__(sha256(key.encode()).hexdigest()[:12])

        async def create(self) -> None: ...
        async def update(self, *, domain: str | None) -> dict | None: ...
        async def delete(self) -> None: ...
```

The app uses the resource class in the same way in each installation:

```python
worker = Cloudflare.Workers(site.id)
await worker.create()
state = await worker.update(domain="www.example.com")
value, expires_at = await worker.get_token()
```

These rules apply to each resource:

- A resource keeps the key that the app gives to it.
- The `__init__` method can make the name from the key, as in the example. If
  the class has no `__init__`, the name is the key.
- The name starts with the `resource_prefix` of the service in druks.toml. The
  provider must get `worker.name`, not the key.
- The `update` method takes one attribute and returns the answer for that
  attribute. The value `None` removes the attribute.
- If the resource does not exist, the `delete` method must not raise an error.
- If the class does not declare `get_token`, the token is the one secret of the
  card. A class declares `get_token` only to give a token with fewer permissions.
- Druks uses a token again until a short time before the token expires.
- The slug of the class is the class name in snake case. `Workers` gives
  `workers`. A class can set `slug` to keep its slug after a rename.
- A step can also raise `ResourceError`. Catch it with the errors of the SDK of
  the provider. Its `status_code` and `reason` are the manager's answer. The
  app can then tell its user why the manager refused a step. A step that got no
  answer has no status code.

To give the token to a sandbox, add the secrets of the resource to the secrets of
the workspace:

```python
class SiteWorkspace(RepoWorkspace):
    @classmethod
    async def get_secrets(cls, site):
        return [*await super().get_secrets(site), *await Cloudflare.Workers(site.id).get_secrets()]
```

The sandbox holds a placeholder in `CLOUDFLARE_API_TOKEN`. The name of this
variable is the service slug and `API_TOKEN`, in upper case. On requests to
`host`, the secrets proxy replaces the placeholder with the token. A sandbox can
hold only one resource of each service.

Druks asks the service's `Authentication` for each token that a sandbox fetches
from the row of the service:

```python
@classmethod
async def issue_token(
    cls, resources: tuple[str, ...] = (), *, name: str = ""
) -> tuple[str, datetime | None]:
```

A resource recipe answers when `resources` names one. Otherwise the default
answers in this order. When `name` is the service slug and the field name, it
answers that pasted field. Under any other name, it answers the installed app's
access token. Without an installed app, it answers the one secret of the row.

When the row holds a credential that no sandbox must get, override
`issue_token`. Return the token and its expiry. When the row cannot give a token until a
person acts, raise `MissingSecretError`.

Before each chat turn, Druks asks the service to prepare an operator's sandbox,
once for each sign-in that the sandbox holds:

```python
@classmethod
async def prepare_sandbox(cls, host: Host, connection: Connection) -> None:
```

The default does nothing. `Github` overrides it to set the git author of the
sandbox's commits. Catch each failure that the sandbox can survive. Log
it. Anything that `prepare_sandbox` raises makes the turn fail.

## Connect provider accounts (OAuth)

Declare the client that people sign in through as `sign_in`, or the service's own
OAuth app as `oauth`. Both have `client_id` and `client_secret`, which the
operator pastes:

```python
class Acme(Service):
    class Authentication(auth.Authentication):
        sign_in = auth.SignIn(
            authorization_endpoint="https://acme.example/oauth/authorize",
            token_endpoint="https://acme.example/oauth/token",
            basic_auth=True,
            identity_endpoint="https://acme.example/oauth/userinfo",
            identity_scopes=("openid", "email"),
            identity_key="sub",
            extra_authorize_params={"access_type": "offline", "prompt": "consent"},
        )
```

`basic_auth=True` sends the client secret with HTTP Basic on the token
endpoint. `basic_auth=False` sends the secret in the body.

An `oauth` way is the service's own app. The operator installs it from the
card. Druks acts with the grant that the install returns. `get_grant()` and
`get_access_token()` on the service read that grant.

`install_params` join the
install request. `Authentication.get_install_endpoint()` names where the
install starts. `Authentication.complete_install(tokens)` records what the
install proves.

`extra_authorize_params` declares special consent-query values for the
provider. The platform adds them to every sign-in that it starts for the service.
The example shows Google's values. Google grants a refresh token only when the
consent asks for `access_type=offline` with `prompt=consent`.

`identity_endpoint` names the provider endpoint that returns the signed-in
account's facts (email, username, name). Druks calls it once at consent and
shows the facts as the connection label in Settings. `identity_scopes` are the
scopes that this call requires. Druks adds them to the consent request.

People sign in through the client when it declares `identity_key`, the
identity fact that names the provider account: `"sub"` for Google, `"subject"`
for GitHub. A fresh sign-in that matches a connection for the same
owner updates that row and does not create a second one. A revoked row that
matches becomes live again and keeps its id.

`field_scopes` are the scopes that a field of an App file typed with the
service needs, such as `("https://www.googleapis.com/auth/gmail.modify",)`.
Druks adds them to the consent request of each App file with such a field. See
[A row that holds a sign-in](#a-row-that-holds-a-sign-in).

Without `identity_key`, an `oauth`
app only installs. The card then offers no sign-in. `identity_key` needs
`identity_endpoint` or a `get_identity` override. `identity_endpoint` needs
`identity_key`. Druks refuses a service that declares one without the other.

Some providers have no such endpoint, or return the facts in a different
shape. Override `Authentication.get_identity` for them:

```python
    class Authentication(auth.Authentication):
        sign_in = auth.SignIn(...)

        @classmethod
        async def get_identity(cls, access_token: str) -> dict:
            payload = await fetch_profile(access_token)
            return payload["data"]
```

`Authentication` also has `get_consent_query(scopes)`, `read_grant(tokens)`,
and `is_grant_revoked(response)`, for a provider that shapes the consent
query, the token answer, or a refused refresh differently.

One provider can serve several services. For example, Google serves both Gmail
and Google Calendar. Each service keeps its own card and its own key.

Share the
provider's declarations through an abstract base. Set `abstract = True`. The
base never registers. Each subclass inherits everything that the base
declares, `Authentication` included. A subclass needs nothing more than its class
name:

```python
class GoogleOauth(Service):
    abstract = True

    class Authentication(auth.Authentication):
        sign_in = auth.SignIn(
            authorization_endpoint="https://accounts.google.com/o/oauth2/v2/auth",
            token_endpoint="https://oauth2.googleapis.com/token",
            extra_authorize_params={"access_type": "offline", "prompt": "consent"},
            identity_endpoint="https://openidconnect.googleapis.com/v1/userinfo",
            identity_scopes=("openid", "email"),
            identity_key="sub",
        )


class Gmail(GoogleOauth):
    pass


class GoogleCalendar(GoogleOauth):
    pass
```

Declare your app's use of the service, with the scopes that your calls need:

```python
class NightWatch(App):
    name = "night_watch"
    acme = Acme.with_scopes("profile.read", "posts.write")
```

A *connection* is one signed-in provider account. A user can have several
connections for each provider. Each mailbox, handle, or workspace can have one.
The platform stores the refresh token, granted scopes, and owner for each
connection. Workflow code reads them through the declaration. It gets one token
for each connection:

```python
for connection in await NightWatch.acme.list_for_account(account_id):
    token = await connection.get_access_token()
```

When your app declares no scopes, read the sign-in facts directly from
the service:

```python
from druks.core.services import Github

sign_ins = await Github.list_for_account(self.account_id)
```

Each connection's `identity["login"]` names the GitHub user. The direct read
does not add the app to the service's scope declarations. An empty list means
that the account has no live sign-in. Both reads exclude revoked connections.

`account_id` is the caller: `self.account_id` in a run body,
`current_account_id.get()` in a route, the handler's argument in a subscriber,
the platform's argument in `list_summaries`.
`await NightWatch.acme.get(connection_id)` returns one connection when your own
row stored its id.

Each connection carries `id`, `scopes`, `identity`,
`account_id`, and `connected_at`. `identity` holds the provider's facts for the
sign-in. `account_id` is the Druks account that signed it in. The `scopes`
value is a list, or `None` when the provider did not report scopes.

The handle serves live connections only. `get` and `list_for_account` return no
revoked connection. Its platform row survives with its owner and identity.
Your rows never need tombstone copies of either.

To start a sign-in, your UI opens `/api/oauth/acme/connect`. The platform
requests the combined scopes from each installed app. It stores the connection
for the signed-in user. A fresh sign-in creates a new connection, unless the
service's `identity_key` matches it to a connection for the same
owner.

To widen the scopes of a connection, open
`/api/oauth/acme/connect?connection=<id>`. Reconsent replaces its tokens. Only
the user who owns the connection can reconsent or revoke it. For another user's
connection, the platform answers 404.

Reconsent names the row. It then also
makes a revoked connection live again under its old id. A fresh sign-in that
matches the `identity_key` does the same.

Add `?next=/night_watch/accounts` to send the user to your page after
consent instead of the generic "connected" page. `next` must be a bare path
that starts with `/`. Druks rejects a URL with a scheme or host. Thus, the
connection flow cannot redirect to another host. Register
`https://<host>/api/oauth/callback` as the provider redirect URI. It serves
each service.

React to sign-ins with signals. The platform publishes
`oauth.connected` when a consent completes. `reconsent` is true when the
consent replaced the tokens of a connection. This happens on reconsent by
id and on an `identity_key` match, for a live or a revoked row.

The platform publishes `oauth.disconnected` after a user revokes a connection.
A replacement of the service's client credentials also publishes this signal.
So does a token refresh that the provider answers with `invalid_grant`. Druks
then revokes that connection, because the provider no longer accepts the grant.

When
the operator disconnects the service in Settings, Druks publishes the signal
for each of its connections. Revocation is a state, not a deletion. Your
subscriber can still read the connection that the signal names. Subscribe in
`subscribers.py`:

```python
from druks.signals import subscribe


@subscribe("oauth.connected", provider="acme")
async def adopt_sign_in(
    provider: str, connection_id: str, account_id: str, reconsent: bool
) -> None:
    if not reconsent:
        WatchedAccount.adopt(connection_id, account_id)


@subscribe("oauth.disconnected", provider="acme")
async def drop_sign_in(provider: str, connection_id: str, account_id: str) -> None:
    WatchedAccount.drop(connection_id)
```

The user sees and revokes everything in Settings: every connection that they
hold, across services. Settings shows revoked connections as history. A
replacement of a service's client credentials revokes its connections. A new
client can never refresh the old client's tokens. The consents stay on record.

`get_access_token` serves the access token that the vault keeps, until five
minutes before the token expires. It lets only one refresher run for each
connection and scope set. This limit is necessary. Two refreshes at the same
time can make the provider revoke the whole connection.

It raises
`OauthRefreshError` when the refresh fails. Then ask the user to reconnect. The
call holds no database connection while it waits or refreshes. Call it from a
step or from `prepare()`, never inside an `atomic()` block.

`get_access_token(scopes=("profile.read",))` asks the provider for a token with
fewer scopes than the grant. If the token goes to a machine that you do not trust, use it.
Pass a subset of the connection scopes.

`get_access_token(min_ttl_seconds=30 * 60)` asks for a token that stays valid
at least that long, such as one that a box holds through an agent run. The
vault serves its kept token while it has that long left. Otherwise one caller
refreshes. The others take its token. A provider whose tokens last less gives a
fresh one. The call then logs a warning.

## App settings and checks

An inner `AppSettings` class defines the settings that the dashboard edits, and
owns their cross-field coherence:

```python
from typing import Literal

from pydantic import Field

from druks.apps import App, AppSettings, Secret


class NightWatch(App):
    name = "night_watch"

    class Settings(AppSettings):
        provider: Literal["none", "acme"] = "none"
        service_token: Secret = Field(
            json_schema_extra={"section": "Acme", "visible_when": {"provider": ["acme"]}},
        )
        webhook_secret: Secret = Field(
            title="Webhook secret",
            json_schema_extra={"section": "Acme", "visible_when": {"provider": ["acme"]}},
        )

        def clean(self) -> dict[str, str]:
            if self.service_token and not self.webhook_secret:
                return {"webhook_secret": "The service token needs a webhook secret. Enter one."}
            return {}
```

Supported display shapes are scalar values, `Literal` choices, and
`SecretStr`, including optional forms. Druks rejects nested Pydantic models.
It redacts secret values and submitted validation errors. Declare a secret
field as `Secret`.

A deployment can also set a `Secret` field from a file in `DRUKS_SECRETS_DIR`
named `apps.<app>.<field>`. The file's value replaces the stored one. The form
shows the field as **Managed by configuration**. Your app needs no change to
support it. `await NightWatch.settings()` returns the file's value. See
[Secret files](configuration.md#secret-files).

A `Literal` field can give each value a label and description through
`json_schema_extra`. `choice_details` maps each value to its `label` and `help`.
Druks rejects a key outside the declared choices when it loads the declaration.
The form shows only the selected value's help and saves the original value:

```python
review: Literal["human", "automatic"] = Field(
    default="human",
    title="Review policy",
    json_schema_extra={
        "choice_details": {
            "human": {"label": "Human review", "help": "Wait for your approval."},
            "automatic": {"label": "Automatic review", "help": "Continue after the automated checks pass."},
        },
    },
)
```

A `str` field can take its choices from a live source, such as a connected
service. Declare it as `Annotated[str, Choices(source)]`, with `Choices` from
`druks.apps`. The async source returns dicts with `value` and `label` strings.
An optional `group` string puts choices under a group heading.

Druks calls each source once for each choices request and shows these fields as
searchable selects.
The select starts with an empty choice. It marks a stored or edited value that
the source no longer lists under **Unavailable choices**. When the source returns
no choices, the field stays a text box.

```python
async def list_board_choices() -> list[dict[str, str]]:
    return [
        {"value": "ops", "label": "Operations board", "group": "Boards"},
        {"value": "dev", "label": "Development board", "group": "Boards"},
    ]


class Settings(AppSettings):
    board: Annotated[str, Choices(list_board_choices)] = Field(default="ops", title="Board")
```

An unset field is an empty, false `SecretStr`. Thus,
`if self.service_token:` reads its state without a guard for
`.get_secret_value()`. A multiline secret, such as a PEM private key, can use
`json_schema_extra={"multiline": True}`. The settings form shows a textarea and
keeps newlines. Storage, redaction, and write-only behavior do not change.

`section` is a plain heading that Druks renders in first-declaration order, with
unsectioned fields first. `visible_when` takes one same-model `{field: [values]}`
condition. The field shows when its controller holds one of the values. The
controller must be non-secret and unconditional. A `Literal` controller
requires declared members.

Hidden fields keep their stored values. Read the resolved model with
`await NightWatch.settings()`. The settings form runs `clean()` against the
resolved settings after the proposed edits and rejects an incoherent save.
`druks doctor` runs the same method over stored settings, so that rows from
older releases or manual database edits remain visible. Workflow settings stay
plain Pydantic `BaseModel` declarations.

An app can add precondition checks through `checks`. These checks supplement
settings validation. Return `druks.doctor.CheckResult`. Druks namespaces the
result. It converts an exception or malformed result into an error. The later
checks still run.

## Cache a provider read

A page reads again on every load and every followed event. A page that shows
what a provider holds, such as a repository's commits, thus asks the provider
each time. Cache the answer instead:

```python
history = await NightWatch.get_cached(f"commits:{repo}")
if history is None:
    history = await list_commits(repo)
    await NightWatch.set_cached(f"commits:{repo}", history, ttl=3600)
```

The cache belongs to the app. Another app cannot read or clear its values. A
value is JSON. `None` means a miss: the app never set the value, its TTL
ended, or the app cleared it. Every value expires. Pass `ttl` in seconds.

When the app changes what the provider holds, such as after a push, call
`await NightWatch.clear_cached(f"commits:{repo}")`. Let the TTL cover a change
that happens elsewhere.

Cache only what the provider can supply again. The cache is Redis. A value can
disappear before its TTL. Keep a record that the app owns in the database.

## Test an app

The Druks installation registers its pytest plugin. An app can request the
fixtures directly without a `conftest.py` or `pytest_plugins` declaration:

| Fixture | Contract |
| --- | --- |
| `druks_db` | A SQLAlchemy `AsyncSession` bound to a per-test transaction. Commits become savepoints. Teardown rolls the outer transaction back. |
| `druks_client` | An authenticated `httpx.AsyncClient` with installed apps mounted. It shares the connection of `druks_db`. A request starts with no session bound, as in production. |
| `druks_redis` | The test Redis database, flushed before the test. |
| `druks_without_dispatch` | Workflow starts and run-phase writes become no-ops. Use it in tests that start no durable engine. |
| `druks_without_remote_config` | Every `.druks` namespace lookup misses. Prompts then resolve to bundled templates. Config resolves to its declared defaults. |

The fixtures are not autouse. A test that requests `druks_client` also gets
`druks_db`. A test accesses Redis only if it requests `druks_redis`.

`druks check app` loads one installed app and checks its subjects, pages,
operations, and routers. It needs no database and no configured install. An
app's CI can run it. It exits non-zero on the first contract that the app
does not obey:

```bash
druks check app field_notes
```

Run a workflow's body against a subject with no durable engine. The run has no
checkpoints, no lifecycle events, and no retries:

```python
from druks.testing import run_workflow

summary = await run_workflow(RecordHeartbeat, subject=None, source="night_watch")
```

`@step` calls inside a `run_multistep` body still need the real engine.

Seed platform-owned run and agent-call rows with plain functions:

```python
from druks.testing import seed_call, seed_run

run = await seed_run(
    druks_db,
    kind=Sweep.kind,
    subject=repository,
    state="running",
)
call = await seed_call(
    druks_db,
    run,
    NightWatch.write_report.id,
    status="running",
)
```

`seed_run` writes both the run row and its DBOS workflow status. That status
determines `Run.state`. `seed_run` requires `kind`. If you seed
`state="parked"`, pass `input_gate`. `seed_call` accepts an instruction's string
ID.

`make_settings(tmp_path, **overrides)` builds isolated Druks settings.
`configure_app_for_test(settings=..., authenticated=False)` returns the mounted
app if a test needs its own client or an unauthenticated request path.
`druks_client` covers the normal authenticated case.

The fixtures never read the runtime's settings. They read
`DRUKS_TEST_DATABASE_URL` and `DRUKS_TEST_REDIS_URL`. The defaults are a local
`druks_test` database and Redis index 15. The fixtures point the code under test
to the same pair. Thus, a run cannot use the values in `DRUKS_DATABASE_URL` or
`DRUKS_REDIS_URL`.

Create the database one time with `createdb druks_test`. The
development Compose project already creates it.

On that database, the plugin creates `citext` and imports installed app models.
It runs SQLAlchemy `create_all`. It builds the DBOS system tables through DBOS
database migrations. It does not reset or drop a schema. It rolls back each test
write through `druks_db`. `druks_redis` runs `FLUSHDB` on the test index.

## Check a manifest file

A manifest is one YAML file that declares an App, a Workflow, a Step, a Service
or a Watcher. `druks check manifest` checks the shape of each file that it
gets, then the names in the files, and then the scripts. It needs no database
and no configured install. Only `--step`, which runs one step, needs one. See
[Try one step](#try-one-step).

```bash
druks check manifest site-builder.yaml wrangler-deploy-repo.yaml
```

The check reads the files as one installation. `--installation <dir>` adds
every `*.yaml` file of that folder, which holds the files that are installed.
A file that you give replaces the file of the folder with the same file name.

```bash
druks check manifest site-builder.yaml --installation manifests/
```

When the check refuses nothing, the command prints `ok` for each file.
Otherwise it prints every refusal of every file and exits non-zero. A refusal
names the file, the key when the refusal has one, and the reason:

```text
druks check manifest:
site-builder.yaml: records.0.fields.1.name: A field cannot take the name 'status'. Druks keeps the names id, key, status, created_at and updated_at for its own values of a record. Give the field another name.
```

First the check decides what one file can decide by itself:

- `apiVersion` is `druks/v1`, and `kind` is `App`, `Workflow`, `Step`,
  `Service` or `Watcher`.
- Keys are camelCase. The check refuses a key that the format does not have,
  and a key that one part of the file has twice.
- The check converts no value. It refuses `key: "yes"`, because `key` takes
  `true` or `false`.
- A type is `text`, `markdown`, `number`, `boolean`, `time`, `slug`,
  `repository` or a name. A field of a record has a `type` or `choices`. A
  field with `choices` and no `type` holds text.
- No field of a record is named `status`. A record has at most one
  `repository` field. A field of a record has no `optional`.
- A workflow has at most one repository: the `repository` field of its
  record, and each input typed `repository`. An input named like the field is
  that field. A run works in one repository, so give each other value the type
  `text`. A Step file can have more than one `repository` input, because it
  runs in the checkout of the workflow that uses it. See
  [A run in its repository](#a-run-in-its-repository).
- A record has at most one field with `key: true`. A `key` field has no
  `many`, because a key holds one value.
- Each entry of `columns` is a field of the record or `status`, once. No
  column is a `markdown` field. The `columns` of a record that a workflow works
  on hold its key. See
  [The home page of an App file](#the-home-page-of-an-app-file).
- The `name` of a record is letters, digits and underscores, and it starts
  with a letter, such as `PeerRepo`. A record does not take the name of a
  type, such as `text`.
- `maxLength` is 1 or more, and `maxItems` is 0 or more.
- A name is in its list once. No two fields of a record have one name, and no
  two inputs, no two outputs and no two `fields` of an input or an output.
- A step has exactly one of `run`, `instruction`, `ask` and `uses`, or none
  of them when each of its outputs has a `value`. `shell` needs `run`. A step
  with `ask` or `uses` has no `outputs`.
- Each output of a step with `instruction` has a `value`. The agent answers
  only the outputs of the instruction.
- An instruction has a `prompt`, or `skills` and no `prompt`.
- `label` on a workflow needs `onDemand`. `onRecordAdd` needs a workflow with a
  `record`.
- A workflow that runs `onDemand` has no input named `repeat` or `report_to`.
  Its Start form uses those names to
  [repeat it](#repeat-a-workflow-from-its-form).
- A Workflow file has no record, so it has no `onRecordAdd` and no `ask`
  step. An `ask` step shows its question on a record, so the check also
  refuses one in a workflow of an App file with no `record`.
- A Workflow file has no `onSchedule`. It belongs to no app, so its runs
  would start as the default account for each person, and no screen lists or
  pauses its schedule. Move the workflow into an App file.
- The `name` of a Step, Workflow or Watcher file is at least three lowercase
  words with hyphens between them, such as `wrangler-deploy-repo`. The `name`
  of a Service file is a slug, such as `resend`. The `name` of an App file is
  a slug too, such as `peer_tracker`.
- A Service file has at least one secret. The `name` of a secret is a slug,
  such as `api_key`, and is in the file once. The check refuses a name that a
  pydantic model cannot take as a field, such as `model_dump`.
- The `name` of an instruction, of a workflow of an App file, of a field of a
  record, of an input and of an output is a slug, such as `compare_peer`.

When each file has the right shape, the check resolves the names. A name that
points to nothing is a refusal. The services that a name can point to are the
services of the apps that the installation enables and the Service files.

- A name is taken once in an installation, by one App, Workflow, Step, Service
  or Watcher. A Service file cannot take the slug of a service of Druks.
- A type that is a name is a record of the app or a service. A field typed
  with a service holds one sign-in, so only a service that people sign in to
  can type a field. A Service file cannot. See
  [A row that holds a sign-in](#a-row-that-holds-a-sign-in) for the rules of
  such a field.
- The `record` of a workflow and each entry of `onRecordChange` are records of
  the app.
- The `instruction` of a step is an instruction of the file. The `uses` of a
  step is a Step file.
- No input and no output of a Step file has only a name. Each workflow that
  uses the file has its own record, so no field gives the type. The `default`
  of an input fits its type. A Step file with a `prompt` has at most one
  `markdown` output.
- Each required input of the Step file of a `uses` step has the name of an
  input of the workflow, a field of its record or an output of an earlier step.
  An input is required when it has no `optional` and no `default`.
- Each entry of `onWorkflowFinished` is a Workflow file or a workflow of the
  same file. A workflow on a record names only workflows on the same record,
  because Druks starts it on the row of the finished run.
- A workflow that runs `onWorkflowFinished` requires no input that is no field
  of its record, because a finished run can leave any value empty. Make the
  input optional, and name it in `needs` when the workflow cannot run without
  it.
- The `watches` of a Watcher is a service that people sign in to, or a service
  with a host and a pasted secret, such as a Service file.
- The `emits.name` of a Watcher is no event that a webhook of Druks declares,
  and no event of another Watcher file. Each name in `emits.fields` is a slug,
  and none is `payload` or `sign_in`.
- Only a workflow on a record whose key is typed with the watched service takes
  the event of a Watcher on a service that people sign in to. The check refuses
  `saves` on that event, and `onEvent` on it in a workflow with another record,
  with no record, or in a Workflow file.
- A secret with a dot, such as `cloudflare.api_token`, is a secret field of
  that service. A secret with no dot, such as `account`, is a field of the
  record that is typed with a service. In a Step file, and in a workflow with
  no record, it is such an input.
- `needs` and `ask` name an input, a field of the record, an output of an
  earlier step, `started_at` or `since`. `needs` on a workflow names no
  output. A name can go through a field that is typed with a record:
  `product.profile`.
- Each value that `ask` names is a text, a markdown, rows, or a `many` text.
  The check refuses each other type, `started_at` and `since`, and a name
  through a `many` field.
- A prompt and a `value` are templates. They read only `record`, `workflow`
  and `workspace`. Each `workflow.<name>` in one is an input, an output of an
  earlier step, `started_at` or `since`. After an `ask` step it can also be
  `answers`. The `value` of an output of an instruction can also read each
  output that its agent answers. Each `record.<name>` is a field of the record. The check also
  refuses a template that does not parse. The prompt of an instruction can
  read a value that only some of the steps that use it have. The check refuses
  only a name that no such step gives, and a step that does not have the value
  reads it as empty.
- No step has the name of a value of its workflow: an input, an output or a
  field of the record.
- No `needs` and no `ask` of a step reads through more than one link:
  `product.profile` and never `product.owner.name`.
- No output of a workflow has a `value`. A step gives the value, and the
  output of the workflow names it.
- An output with only a name has the name of a field of the record, or of a
  typed output that a step, its instruction or its Step file gives. An output
  is typed when it has a `type`, `choices`, `fields` or a `value`.
- An output of an instruction with only a name gets one type from all the
  workflows that use the instruction. The check refuses the output when two
  of them give it another `type`, `choices`, `many`, limit or `fields`. Give
  such an output a `type`.
- `onSchedule` is a cron of five fields, or the name of a `time` field of the
  record. On a Watcher it is a cron of five fields.
- Two workflows that run `onRecordAdd` on one record give an input of one name
  the same type. An input with the name of a field takes the type of the
  field.
- A workflow that runs `onRecordAdd` does not require an input that holds rows
  of a record, unless the input has the name of a field. The add takes no
  rows, so no add can start that workflow. Make the input `optional`.
- A workflow that runs `onRecordChange` has a `record`. Each entry of
  `onRecordChange` is that record, or a record that it links to: it has a
  field typed with the entry, or a `many` field that lists it. No change of
  another record reaches a row of the workflow.
- A workflow that runs `onRecordChange` or `onSchedule` does not require an
  input that is no field of its record. A change, a tick and a start at a time
  give no inputs, so none of them can start that workflow. Make the input
  `optional`. The rule holds also for an input with a `default`, because a
  `default` fills only the start action.
- A workflow that runs `onRecordChange` or `onSchedule` has no name in `needs`
  that reads an input that is no field of its record. A change, a tick and a
  start at a time give no inputs, so the need is always empty, and none of them
  starts the workflow. The rule holds also when the workflow runs `onDemand`. A
  need on `started_at` or `since` stays.
- A workflow on a record whose rows hold a sign-in has no `onEvent`. A row
  holds a sign-in when the key of its record is typed with a service. An event
  starts its runs as the person of the delivery or the default account, and a
  run on a sign-in must be the run of the person who signed in.
- A workflow with no record does not run `onWorkflowFinished` after a workflow
  on a record whose rows hold a sign-in. Its run would get the values of the
  run of the person who signed in, and a run with no record shows to each
  person who can use the app.
- An input with only a name has the name of a field of the record. An input
  or an output does not take the name `started_at`, `since` or `answers`,
  because Druks gives each run a value of that name. No input and output of a
  workflow have one name.
- No two instructions of an App file have one name, and no two of its
  workflows. An instruction has at most one `markdown` output, because one
  call keeps one document.
- An instruction that no step uses gives each of its outputs a `type` or a
  `value`, because no workflow gives the type. This holds in an App file and
  in a Workflow file.
- No workflows start each other with no end. A workflow starts each other
  workflow that names its record in `onRecordChange`, and each workflow that
  names it in `onWorkflowFinished`. The check refuses a circle of any length,
  in one App file or between Workflow files, and names its workflows. It
  shows one circle at a time. A workflow that names its own record in
  `onRecordChange` is not a circle. Two workflows of one record that each
  name that record are a circle, because each one starts the other. The check
  does not see a start through `onEvent`.
- Each `onEvent`, on a workflow or in the `saves` of a record, names an event
  that exists. An event is one that a webhook of Druks declares in `events`, or
  the `emits` of a Watcher file of the installation. A file follows a workflow
  with `onWorkflowFinished`, not with an event.
  `druks check manifest` loads the apps that the installation enables, as the
  start does, so it knows the events of their webhooks.
  Each filter names a field of its event. On a workflow with a record, and in
  the `saves` of a record, the event has a field with the name of the `key`
  field of the record.
- A workflow, or the `saves` of a record, has no filter that asks for an event
  that Druks drops: `author_is_bot: true`, `author_can_write: false` or
  `is_fork: true`, with the value true or false. No such event starts a
  workflow or saves a row. Another value, such as the text `"true"`, is a
  filter like any other.
- A record with `saves` has a `key` field, and the key is not `editable`. No
  record lists it in a `many` field, and its rows hold no sign-in.
- For each event of the `saves` of its record, a workflow that runs
  `onRecordAdd` does not require an input that is no field of the record and
  that the event does not have, and it has no name in `needs` that reads such
  an input. That event can never start the workflow, and the record has no add
  action that could give the input. When the workflow also runs
  `onRecordChange`, `onSchedule` or `onWorkflowFinished`, the rule of that start
  refuses the input instead.
- For each event of its `onEvent`, a workflow does not require an input that is
  no field of its record and that the event does not have, and it has no name in
  `needs` that reads such an input. That event can never start the workflow.
  When the workflow also runs `onRecordChange`, `onSchedule` or
  `onWorkflowFinished`, the rule of that start refuses the input instead.
- A `many` field that lists a record with no `key` field loses no rows. An
  output of a step with the name of the field replaces all rows of that
  record. The check then refuses a workflow that works on the listed record,
  a field without `many` that has the listed record as its type, and an
  `editable` field of the listed record. With no such output, the check
  refuses a listed record that no workflow works on, because nothing writes
  it. A listed record with a `key` field passes each
  of these.
- Two records can list one record. A listed row belongs to one row of one of
  them. The check refuses a `many` field that lists the record that holds it.
  It also refuses records that list each other in a circle of any length,
  and names them.
- A `key` field is not typed with a record, because a key is a value of the
  row itself. A field typed with a service is the `key` of its record, so a
  record holds at most one sign-in. No field, input or output is typed with a
  record whose key is a sign-in, and no `many` field lists it. Such a record
  lists no record, and a workflow on it names only its own record in
  `onRecordChange`.
- No output is typed with a service, and no output of a step has the name of
  a key that is a sign-in. An input typed with a service has no `default` and
  no `many`. Only the person who signed in names a sign-in.
- A name with no dot in the `secrets` of a step names the key of the record
  of the workflow, typed with a service that declares a `host`. A Step file
  names its input typed with such a service, and a workflow uses the Step
  file only when the key of its record has that name and that type. A
  workflow with no record, also a Workflow file, gives no sign-in to a box. A
  workflow that works in a repository gives no sign-in to `github`. See
  [The sign-in in a box](#the-sign-in-in-a-box).
- A field, an input or an output that links to one row of a record holds the
  key of that row. The check refuses it when the record has no `key` field.
- The `default` of an input fits the type, the choices and the limits of the
  input. For an input named like a field, they are those of the field. A
  number is not a text, such as `"3"`. A time is a text, such as
  `"2026-12-02T10:00:00Z"`.
- An app does not take the name `workflows`. Druks keeps that name for its
  own routes.
- A record does not take a reserved name: `transcripts`, `pages`, `uploads`
  or `actions`, in any case. Druks keeps these names for its own routes of
  each app. A record also does not take the name of a service, because a
  field of that type holds one sign-in.
- A field does not take the name `id`, `key`, `status`, `created_at` or
  `updated_at`. Druks keeps these names for its own values of a record. `key`
  is the name that Druks shows for a row on each screen, run and event, and
  `status` is the state of the latest run of a row. A field takes each other
  name, such as `session` or `peer_id`.
- No two records of the installation have one name, in one App file or in
  two. The check compares the names in snake case, so `PeerRepo` and
  `peer_repo` are one name.
- `python` names one installed top-level package, with no dot. The check
  looks at the package and runs none of its code. It refuses a package with a
  `services` module, because each service is its own package or a Service
  file. It refuses a `models` module and a `migrations/` folder, because the
  file makes the tables of the app. It refuses a `manifest` module, because
  Druks makes that module.

A `run` step, a Step file and a Watcher each hold a script in `run`. `shell`
says whether it is `python` or `bash`. A script with no `shell` is bash.

- The check refuses a script that does not parse. It parses Python with
  `compile()` and bash with `bash -n`, on the machine that runs the check. The
  refusal names the line of the script.
- `druks check manifest` also lints each script that parses: Python with
  `ruff check` and bash with `shellcheck`. A finding is a refusal, with the
  line, the tool and the code of the finding. Both tools run with their
  defaults. They read no configuration file.
- The lint needs ruff for a Python script and shellcheck for a bash script.
  When the tool is not installed, the command stops and names the tool to
  install. `--no-lint` skips the lint. The check still parses each script.

```bash
druks check manifest site-builder.yaml --no-lint
```

```text
druks check manifest:
wrangler-deploy-repo.yaml: run: Line 3 is not bash: syntax error: unexpected end of file. Correct it.
peer-tracker.yaml: workflows.0.steps.1.run: Line 1: ruff F401: `os` imported but unused
```

### Try one step

`--step <workflow>.<step>` runs one step of a workflow of the files on a
sample, and prints what the step answers. It saves no row of a record, makes
no run, and writes no feed line.

```bash
druks check manifest peer-tracker.yaml --step compare_peer.tabulate --input sample.json --account ana
```

The files are checked first, as without `--step`, together with the manifest
files of the install. A file that the check refuses runs no step.
`--installation` does not go with `--step`.

`--step` needs a configured install, because a step runs in a box of the
install: run the command where `druks.toml` is, or set `DRUKS_CONFIG`.
`--account` names a person of the install by username, and it is required with
`--step`. The step runs as that person, as in a run that the person starts. A
sign-in that the step uses must be theirs, and the box is theirs. Card secrets
are those of the install, as in a run.

`--input` is a JSON file with what the step reads:

```json
{"record": {"repo": "getdruks/druks", "stars": 12}, "workflow": {"title": "Q3"}}
```

The step reads `record` from the sample, not from a table, and `workflow` as
the values of a run: the inputs of the workflow and the outputs of the steps
above it. With no `--input`, both are empty. `started_at` is the time of the
command, in the time zone of the person, and `since` is empty, unless
`workflow` gives them. An input named like a field takes the field of `record`
that the sample gives, as a run takes it from its row. Druks refuses a name in
`record` that is no field of the record, a name in `workflow` that is no input
and no output above the step, and a `record` for a workflow with no record.

The step does what it does in a run, from the same code. Its `needs` can skip
it, a `uses` step checks the inputs of its Step file, and `value` outputs are
filled. A skipped step prints the needs that skipped it.

- A step with `run`, a `uses` step on a Step file with `run`, and a step with
  only `value` outputs, print the answer as JSON. A script runs in a box of
  its own and reads the sample on stdin, as in a run. A workflow with a
  repository takes the repository from the sample, at the head commit of its
  default branch. An output named like a field is printed, not saved.
- A step with `instruction`, and a `uses` step on a Step file with a `prompt`,
  print the prompt that the agent would get, and the JSON schema of the answer
  that the step expects. The command calls no agent. A read of `workspace`,
  such as `{{ workspace.repo_path }}`, prints as `<workspace.repo_path>`,
  because only a box has it.
- An answer that fits no output, a `value` that does not fit, a script that
  fails, a missing required input of a Step file, or a sign-in of another
  person, prints the reason of a run, and the command exits non-zero.

Druks refuses an `ask` step, because nobody answers it at a command line, and
a name that is no step of the files, with the steps that are there. A Step
file runs only through the `uses` step of a workflow: give both files and name
the workflow step, such as `--step deploy_site.deploy`.

## Install an App file

Put the App file in `<DRUKS_DATA_DIR>/manifests/`, run `druks init-db`, and
restart Druks. Druks reads
every `*.yaml` file of the folder when it starts, and makes one app for each
App file. The app has the `name`, the `icon` and the `description` of the file.
Druks makes nothing from a Step file yet. A Watcher file runs on its cron; see
[A Watcher file](#a-watcher-file).

A Workflow file belongs to the installation, not to an app. Druks makes its
workflow with the kind of the file name, such as `osv-scan-dependencies`, and
each of its instructions with the id `<file name>.<name>`. Every account can
use the workflow and open its runs, agent calls and artifacts. No team rule of
an app applies to it. Settings and the dashboard do not list them yet.

A Workflow file that runs `onDemand` has one start action, and a Workflow file
with no `onDemand` has none. The action is the route
`POST /api/workflows/<file name>/start`. The tool is `start_<file name>`, with
each hyphen as an underscore, such as `start_osv_scan_dependencies`. The text
of the tool is the `description` of the file, or else "Start
osv-scan-dependencies.", and then the names of the inputs. Each account that
is signed in can call the route and sees the tool. The run starts as that
account, with no record. The body, the `default` of an input, the `needs` and
the answer are those of the start of a workflow of an App file with no
record, which this section describes below.

The page Workflows, a link in the sidebar of Druks at `/core/workflows`, lists
each Workflow file that runs `onDemand`, by name, for every account. Every page
of Druks belongs to an app, and a Workflow file belongs to none, so Core, the
built-in app of Druks, keeps this page. The top bar of the page thus shows
"Core". Each
shows its `description`, its latest run that you may see, and a form that
starts it or [repeats it](#repeat-a-workflow-from-its-form), as
[the home page of an App file](#the-home-page-of-an-app-file) shows a workflow
with no record. The name of the file is its title, with each
hyphen as a space: "Osv scan dependencies".

A Service file belongs to the installation too. Druks makes a service with the
slug of its `name`, and with its `host` and its `description`:

```yaml
apiVersion: druks/v1
kind: Service
name: resend
description: Sends the email of an app.
host: api.resend.com
secrets:
  - name: api_key
    label: API key
    help: Create a key at resend.com/api-keys.
```

The service has a card on the Services page, with one secret field for each
entry of `secrets`. The `label` is the title of the field, and the `help` is
its help text. A file can also list `facts`, with the same three words. A fact
is a text field of the card that is not a secret, such as the id of an
account. A name is in one of the two lists only. An admin pastes the secrets
on the card and saves them. Like a
service of Druks, `[services.<slug>]` in druks.toml can turn it off. Until an
admin connects it, `druks doctor` shows it as pending. A Service file has no
sign-in, so no field can be typed with it.

Druks makes one instruction for each instruction of the file, with the id
`<app>.<name>`, the `prompt` and the `description`. A prompt reads a value
that the call does not give as empty. An instruction with `skills` and no
`prompt` gets one fixed prompt: follow the skills. Settings lists it with each
other instruction. Its agent gets no plugins and no MCP servers. Its box holds
exactly the skills that it lists, and no skill when it lists none. A skill that
an admin enables later does not change it. If a listed skill is not added, or is
disabled, the step fails before its box starts, and the failure names the
skill. Installing a file adds no skill. The agent
answers with one value for each output of the instruction that has no
`value`, and Druks keeps the answer as plain JSON:

| Output | Answer |
| --- | --- |
| `text`, `markdown`, `slug` | Text, at most `maxLength` characters. With no `maxLength`, `text` holds 2,000 characters and `markdown` 64,000. |
| `repository` | A repository of GitHub as `owner/name`, such as `acme/site`: one owner, one slash and one name, with the characters that GitHub allows. At most `maxLength` characters, or 140 with no `maxLength`. A run works in a checkout of it: see [A run in its repository](#a-run-in-its-repository). |
| `number` | A number from `minimum` to `maximum`. |
| `boolean` | True or false. |
| `time` | A time. A time with no offset is UTC. |
| `choices` | One of the choices. |
| A record | Text: the key of one row. |
| `many` with a plain type | A list of at most `maxItems` values. |
| `many` with a record | A list of rows. A row has each field of the record, and each field but its `key` field can be empty. |
| `fields` | One row with these fields. A field of the row can be empty only when it is `optional`. |

When the answer of the agent does not fit, Druks asks the agent once more and
gives it the reason. When the second answer does not fit either, the run fails.
The failure names the step, the workflow, and each output that does not fit
with the value that the agent gave. It says to start the workflow again, or to
make the prompt ask for the outputs.

An output with only a name takes the type, the `choices`, `many` and the
limits of the field of the record with that name, or else of the output with
that name. When more than one workflow uses the instruction, the first of
them in the file gives the type. An `optional` output can be empty. A name of
the file never becomes a name of Python, so an output and an instruction can
take any name, such as `copy` or `settings`.

Druks makes one workflow for each workflow of the file, with the kind
`<app>.<name>`. A workflow with a `record` is about that record, and the app
lists the record as a subject. The inputs of a start are the `inputs` of the
workflow, with the types and the limits of the table above. An input that is
not `optional` is required, except an input named like a field of the record:
the row has that field. An optional input that a
start leaves out is empty: a `default` fills only the start action.

A run first reads its values, in one checkpoint, so a replay reads the same
values. An input named like a field that the start leaves out takes the value
of the field. Its `default` fills it only when the field is empty too: null, an
empty text or an empty list. An input named like a field that the start gives
goes to the field, when the row holds another value, and the feed of the row
shows a line with the name of the field. `false`, `0` and an empty text are
values that a start gives. A link input holds the key of the linked row. An
input named like a field takes no other `type` and no other `many` than the
field: the check refuses it.

Druks gives each run two times, as texts in the time zone of the account of the
run. `started_at` is when the run first started. A replay and a retry keep it.
`since` is the `started_at` of the last run of the workflow on the row that
finished. A run that failed or that a person cancelled does not count. `since`
is empty on the first run, and for a workflow with no record. A prompt, a
`value` and the JSON of a script read them as `workflow.started_at` and
`workflow.since`.
`Workflow.start()` takes the inputs as one mapping, so an input can take any
name, such as `subject`.

A run goes through the steps of its workflow from the top. Druks runs a `run`
step, an `instruction` step, an `ask` step, a `uses` step and a step with only
`value` outputs.

A step with `secrets` gives its box the secrets that it lists. Only a step
with `run` or `instruction` takes `secrets`. A `uses` step gives its box the
`secrets` of its Step file. A name such as
`cloudflare.api_token` is a secret field of the card of a service. The box
holds a placeholder in `CLOUDFLARE_API_TOKEN`: the slug and the field, in upper
case. The secrets proxy puts in the key only on requests to the host of the
service, so the key never enters the box. The box also gets each fact of that
card as a variable, such as `CLOUDFLARE_ACCOUNT_ID`. A script that needs another
name copies the variable: `STRIPE_API_KEY=$STRIPE_SECRET_KEY stripe ...`. If
the card does not hold the secret, the step fails before its box starts, and
the failure names the service. The check refuses a secret of a service with no
host, and of a service whose key issues tokens. A name with no dot, such as
`account`, gives the box the sign-in that the key of the row holds: see
[The sign-in in a box](#the-sign-in-in-a-box).

A step with `needs` runs only when each value that it names has a value. Druks
reads each name as a value of the run, or else as a field of the record, also
through one link, such as `product.profile`. When the run and the record both
have a value for the name, the value of the run counts. A need through a link
reads the record, because a link input holds only the key of its row. A need is empty when it has no
value, or holds an empty text, an empty list or `false`. The number 0 is a
value, and a need that names `started_at` or `since` is never empty, because
Druks gives them to each run. Druks skips a step with one empty need: the step starts no box and
writes nothing, and the feed of the row shows a "Step skipped" line with the
name of the step. The steps below still run, and the run has no answer of the
skipped step: a template reads such an output as empty, and the JSON of a
script does not hold its name.

Druks fills an output that has a `value` itself, before the box of the step
starts. The template reads `record` and `workflow`, as the JSON below holds
them, so it reads the answers of the steps above and not those of its own
step. No box exists then, so a `value` reads `workspace` as empty. An output with a `value` and no `type` is a `text`. What the output
takes depends on its type:

```yaml
steps:
  - name: total
    outputs:
      - {name: price, type: text, value: "{{ workflow.amount }} {{ workflow.currency | upper }}"}
      - {name: stars, type: number, value: "{{ workflow.amount }}"}
      - {name: labels, type: text, many: true, value: "{{ workflow.tags }}"}
```

- An output of the type `number`, `boolean` or `time`, a `many` output and an
  output with `fields` keep the type of the expression. `stars` is a number and
  `labels` is a list. A text that reads as a number or a list becomes one
  there: the text `12` is the number 12.
- An output of each other type takes the text that the template gives. A null
  and a missing value read as an empty text there.

Druks checks a filled value as it checks an answer of a script. A value that
does not fit fails the run, and the failure names the step and the output. An
value that is null, missing or an empty text fills nothing: the run fails when
the output is not `optional`. A
filled value goes where an answer goes.

A `run` step runs its script in a box of its own: with `bash`, or with
`python3` when `shell` is `python`. Nothing on disk passes from one step to the
next. The script reads one JSON object on stdin:

```json
{
  "record": {"name": "acme", "plans": [{"code": "team", "summary": null, "tier": "team"}]},
  "workflow": {"subject": "Plans"}
}
```

- `record` holds the fields of the row by name. It is `null` when the workflow
  has no record. A link holds the fields of the linked row. A `many` field that
  lists a record holds its rows. A link inside a linked or a listed row holds
  the id of that row.
- `workflow` holds the inputs of the run and the answers of the steps above it,
  by name.

The script prints one JSON object with the `outputs` of the step that have no
`value`, and writes
each other line to stderr. Druks checks the answer: each name, each type and
each limit. An output that the script leaves out fails the run, unless the
output is `optional`. A step with no `outputs` can print nothing. Each answer
stays in the run, and a later step reads it as `workflow.<name>`.

An answer named like a field of the record goes to that field when the step
ends. A link field takes the key of a row. The feed of the row shows one
"Fields written" line for each step that wrote fields, with the step and the
names of the fields, such as `score: stars`.

An answer named like a `many` field that lists a record saves its rows by the
key of the listed record. A row with a known key takes each value of the new
row. A row with a new key is added. Each other row stays, so no answer removes
one row. A key names a row only among the rows of one owner row: the plan
`team` of one Vendor and the plan `team` of another Vendor are two rows. A key
twice in one answer fails the run. When the listed record has no key, the
answer replaces the rows of the owner row. A row that lists rows itself saves
them by the same rule, and a null there changes no row. The step saves its
fields and its rows together, or none of them. The feed line gives the count
of each change, such as `research: plans (1 added, 1 updated)`.

The run fails, and the failure names the step, when the script exits with an
error, or when a step with `outputs` prints no JSON or an answer that does not
fit them. The failure holds the end of stderr, and the step writes no field. The timeout of
a step is 10 minutes.

An `instruction` step calls the instruction of the file that it names, once.
The prompt reads `record` and `workflow` with the values that the JSON above
holds. The agent answers in a box of its own, and Druks checks the answer
against the outputs of the instruction. An answer goes where the answer of a
script goes: to the field with its name, or else it stays in the run. An
optional output that the agent leaves empty changes nothing. Druks fills each
output of the instruction that has a `value` after the answer, so its template
also reads the answer of the agent as `workflow.<name>`:

```yaml
instructions:
  - name: discover
    prompt: "Find the plans of {{ record.repo }}."
    outputs:
      - {name: questions, type: text, many: true}
      - {name: asked, type: number, value: "{{ workflow.questions | length }}"}
      - {name: report, type: markdown, label: Vendor report}
workflows:
  - name: research_vendor
    record: Vendor
    steps:
      - {name: scout, instruction: discover}
      - {name: enrich, needs: [questions], instruction: discover}
```

Druks keeps the `markdown` output of an instruction as the document of the
call, under the `label` of the output, or else under its name. When two steps
of a run call one instruction, the second call goes on in the agent session of
the first, so `enrich` knows what `scout` found. A step that must start fresh
names another instruction. The call waits for quota as each instruction call
does.

A `uses` step runs a Step file inside the run, as one step. A Step file holds
a step that two or more workflows use: a script in `run`, or a `prompt` with
its `skills`. It brings its own `secrets` and outputs:

```yaml
# wrangler-deploy-repo.yaml
apiVersion: druks/v1
kind: Step
name: wrangler-deploy-repo
inputs:
  - {name: repo, type: repository}
  - {name: branch, type: text, default: main}
outputs:
  - {name: url, type: text}
secrets: [resend.api_key]
run: |
  ...

# in an App file
steps:
  - name: publish
    uses: wrangler-deploy-repo
```

A Step file reads only its inputs, so it runs the same in each workflow that
uses it. Each input takes the value with its name: a value of the run, or
else a field of the record. An input with no value takes its `default`. A
required input with no value fails the run, and so does a value that does not
fit the input. The failure names the input. To skip the step instead, put
`needs` on the `uses` step. The
script reads `{"record": null, "workflow": {...}}` on stdin, and a prompt
reads `workflow.<name>`. `workflow` holds the inputs, `started_at` and
`since`. A `repository` input holds the name of the repository as a text: a
Step file runs in the checkout of the run, as
[A run in its repository](#a-run-in-its-repository) says.

Druks checks the answer against the outputs of the Step file. An answer goes
where the answer of a script goes: to the field with its name, or else it
stays in the run. A Step file with a `prompt` is one instruction call, as an
`instruction` step is, and its instruction has the name of the file. When two
`uses` steps of a run name one such file, the second call goes on in the agent
session of the first.

An `ask` step asks a person and waits:

```yaml
steps:
  - {name: scout, instruction: discover}
  - {name: clarify, ask: [profile, questions]}
  - {name: enrich, instruction: discover}
```

Each item of a `many` text that `ask` names is one question with a text box.
Each other value is context above the questions: Druks shows a `markdown` as
`ui.Markdown`, a `text` as `ui.Text`, and rows as a `ui.Table` with one column
for each plain field. An empty value shows nothing. Druks reads each name as a
`needs` name: a value of the run, or else a field of the record. The run waits
on the page of the record, and Druks tells the account of the run, as for each
run that waits. The person sees the context and one question at a time, on the
page and in Slack. Next shows the next question, and Back shows the question
before with its answer. In Slack, Next and Back change the same message. Stop
is on each question, and the last question has Continue in place of Next.
Continue sends every answer together, and the run sees none before it. A step with context and no question
shows the context with the two controls.

After Continue, each later step reads `workflow.answers`: one text for each
question, in the order of the questions. A question that the person left empty
gives an empty text. A later `ask` step replaces `workflow.answers`. After
Stop, the run ends there as finished, and the feed of the row shows a "Run
stopped" line with the name of the step and of the person. The steps below do
not run, and the run returns the outputs that it wrote so far. When each value
that `ask` names is empty, Druks asks nobody, and the run ends there as
finished too, with no line on the feed. To go on with the steps below
instead, put `needs` on the `ask` step: a skipped step does not end the run.

Each step is one checkpoint of the run, `<kind>.step.<name>`. An `ask` step is
the checkpoint `<kind>.step.<name>.read`, and the run then waits on the gate
`ask`. An `instruction`
step, and a `uses` step on a Step file with a `prompt`, is three:
`<kind>.step.<name>.read` holds what the step read and whether
its `needs` skipped it, `<kind>.step.<name>` holds the answer of the agent, and
`<kind>.step.<name>.write` holds what the step wrote. A recovered run
does not run a finished step again, and a step that the run skipped stays
skipped, also when its need has a value by then. So a run that stopped after
the agent answered does not call the agent again. A step that was running when
Druks stopped runs again, in a new box, so write a script that can run twice. When the last step ends, the run returns the
`outputs` of the workflow that the run wrote. When a chat started the run,
Druks gives that result to the agent of the chat.

Druks makes one table class for each record of the file, as a Python app
writes in `models.py`. The table is `<app>_<record>`, with the record name in
snake case. A record that a workflow of the file works on is a
`StoredSubject`, and each other record is a `Model`. Each field is one column
with the name of the field. A field is not an attribute of the class, so code
of the `python` package writes and reads a row by the field names through the
table of the class, such as `insert(Peer.__table__).values(repo=...)`:

| Field | Column |
| --- | --- |
| `text`, `markdown`, `slug`, `repository` | Text. `choices` add no constraint. |
| `number` | A number. 12 stays 12, and 1.5 stays 1.5. |
| `boolean` | True or false. |
| `time` | A time in UTC. |
| A record | The id of one row of that record. |
| A service | The id of one sign-in to that service, which links the sign-in. See [A row that holds a sign-in](#a-row-that-holds-a-sign-in). |
| `many` with a plain type | One JSON column that holds the list. A list of times holds each time as its text in UTC, and Python reads each one back as a time. |
| `many` with a record | No column. The listed record has one column `_<record>_id` for each record that lists it, and each row names the row that holds it in one of them. |

The `key` field must have a value, and no two rows have the same key. The key
of a listed record is unique only among the rows of one owner row. Each other
column can be empty. A
record shows itself by the value of its `key` field.

Druks makes one add action for each record that a workflow of the file works
on. The action is the route `POST /api/<app>/actions/records/<record>/add`,
with the record name in snake case, and the tool `<app>_add_<record>` for
agents. The text of the tool is "Add a Vendor.", then the `description` of
the record, and then the workflows that the add starts: "The add starts:
research_vendor." Each account that can use the app can add a row. A record with
`saves` has no add action, because only its events add rows. The actions on a
row whose key is a sign-in are only for the person who signed in: see
[A row that holds a sign-in](#a-row-that-holds-a-sign-in).

The body of the add holds the `key` field and the inputs of each workflow that
runs `onRecordAdd` on the record, with the types and the limits of the table
above. An input that one of these workflows requires is required. An input
that the call leaves out takes its `default`, a required one too, or else stays
empty. An input
that is not required and holds an empty text stays empty. An input
named like a field gives the value of that field. Druks checks each other
input and gives it to the runs that the add starts, and does not keep it in
the row. An input that holds rows of a record is not in the
add. The `help` of the `key` field, or of an input, or else of the field that
gives the type of the input, is the description of its argument in the tool.

The value of a field that links to a record is the key of one row of that
record. When the record lists this record in a `many` field, the new row also
joins the list of that row. A value outside the choices or the limits, or a
key that names no row or more than one row, is a 422 that names the field, and
Druks makes no row. A key that is taken is a 409 that names the key. The key of
a listed record is taken only among the rows of its owner row.

Druks asks GitHub about each `repository` value of the body: the `key` field,
and each input of the type `repository`. A `many` value is read name by name.
When the GitHub App of the installation covers the repository, Druks reads it
through the App. Else Druks reads it with no token, which works for a public
repository, also when GitHub is not connected. The row keeps the name as
GitHub spells it, so `ACME/Site` becomes `acme/site`, and a renamed repository
takes its new name. So one repository is one key, and the row gets the events
of GitHub, which carry that name. When GitHub finds the repository through
neither read, the add is a 422 that names the repository: it does not exist,
or it is private and the GitHub App of the installation is not installed on
it. The message names the App, or says to connect one when the installation
has none. Each other answer of GitHub is a 502 that names its status, and so is no
answer.
Druks reads before it writes, so a refused add makes no row and starts no run.
Druks does not ask GitHub about a repository that an event saves, that an
agent or a script answers, that an event or a finished workflow gives to a
start, or that a person answers to an `ask` step. Nor does it ask about a
repository inside the `fields` of an input, in a row of a record, or in the
key that a link gives. Such a value only has the form `owner/name`. A run reads
its repository again when it starts, as
[A run in its repository](#a-run-in-its-repository) says.

After the add saves the row, it starts one run of each workflow that runs
`onRecordAdd` on the record, in the order of the file. Each run starts as the
account that added the row, and gets the inputs that its workflow declares.
The row and the runs are one transaction: when the add fails, Druks makes no
row and starts no run.

Druks reads the `needs` of each of these workflows as the start action does.
When one is empty, the add starts no run of that workflow. This is no failure:
the row stays, the other workflows start, and the add answers 201. Druks makes
no failed run for that workflow, and nothing starts it later by itself. A
person starts it when it also runs `onDemand`, or another start of the
workflow does.

The add answers 201 with the `id` and the key of the new row. `started` holds
each workflow that started, with the id of its run. `not_started` holds each
workflow that did not start, with its empty needs. Both lists are always in
the answer:

```json
{
  "id": 12,
  "key": "getdruks/druks",
  "started": [{"workflow": "research_vendor", "run": "0197c2f4-6f0e-7c3a-9d53-2f1f5a1f0b11"}],
  "not_started": []
}
```

A workflow `compare_peer` with `needs: [product.profile]` does not start on a
Peer whose product has no profile. The answer of that add holds
`"not_started": [{"workflow": "compare_peer", "row": 12, "needs": ["product.profile"]}]`,
with the id of the row in `row`.

A new row that joins the list of a row changes that row. The add then starts
the workflows that the change starts, as [a change of a row](#a-change-of-a-row)
says, but none on the new row: `onRecordAdd` is the start for the new row. The
answer names these runs in the same `started` and `not_started`.

Druks makes one edit action for each record with an `editable` field. A
`many` field that lists a record is not in the edit. The
action is the route `POST /api/<app>/actions/records/<record>/<row_id>/edit` and
the tool `<app>_edit_<record>`, with the text "Edit a Vendor." and then the
`description` of the record. The `row_id` is the id of the row. The body
holds only the `editable` fields, and each one is optional. A field that the
call leaves out keeps its value. A field given as null or as an empty text
becomes empty, except a key. Druks writes only the columns of the fields that the call gives. A link
field takes a key, as in the add, and the row moves to the list of the row that
the key names. A key that a row of that list has is a 409. The tool drops
an argument that is null, so an agent cannot empty a field with the tool.
A field that is not `editable`, or a value that the add would
refuse, is a 422. Druks asks GitHub about a `repository` value that the edit
gives, as the add does. An `id` that names no row is a 404. A step can write the
same field later, and the last write wins.

The edit writes only the fields whose value differs. A link that names the row
that it names already, and a time that is the same instant in another offset,
are no change. The edit then starts the workflows that its change starts, as
[a change of a row](#a-change-of-a-row) says. When it moves the row to the list
of another row, it also changes the row that listed it before and the row that
lists it now. The edit and its runs are one transaction. The edit answers 200
with the `id`, and with `started` and `not_started` as in the add. An edit that
changes nothing answers both lists empty.

Druks makes one remove action for each record that a workflow of the file
works on, a record with `saves` included. The action is the route
`DELETE /api/<app>/actions/records/<record>/<row_id>` and the tool
`<app>_remove_<record>`, with the text "Remove a Vendor." and then the
`description` of the record. The remove first cancels the live runs of the row
for each workflow of the record, the going run and the waiting run. It also
cancels the live runs of each row that Postgres deletes with it: the rows that
the row lists, and the rows that they list. It stops the
[repeats](#repeat-a-workflow-from-its-form) of each of those rows. Then it
deletes the row, and Postgres empties each link to it. DBOS cancels a run at once, outside the
transaction of the delete, so a run stays cancelled when the delete fails.

A removed row that a row lists changes that row, and the remove starts the
workflows that the change starts, as [a change of a row](#a-change-of-a-row)
says. A row that Postgres deletes with the row, and a link that Postgres
empties, change nothing. The remove answers 200 with `started` and
`not_started`, as in the add.

Druks makes one list action for each record of the file. The action is the
route `GET /api/<app>/actions/records/<record>` and the tool
`<app>_list_<record>`, with the text "List the rows of Vendor." and then the
`description` of the record. An agent reads the id of a row there, and gives
it to the edit, the remove and the start. The list reads only. It answers
`rows`, newest first by id, and `next_cursor`:

```json
{
  "rows": [
    {
      "id": 7,
      "key": "acme/billing",
      "owner": null,
      "fields": {"repo": "acme/billing", "stage": "watched"}
    }
  ],
  "next_cursor": null
}
```

`key` is the value that the row shows itself by, and null for a record with
no key field. `fields` holds each field by its name. A link holds the `id`
and the `key` of the linked row, or null. A `many` field that lists a record
is not in `fields`: the list of that record gives its rows, and `owner` gives
the `record`, the `id` and the `key` of the row that lists each one. A
`markdown` field is in `fields` only when the call gives `key`, so a list of
many rows stays short.

The call takes these arguments, each optional:

- `limit`: at most this many rows, from 1 to 200. With no `limit`, the list
  answers 50 rows at most.
- `before`: only the rows older than this id. Give the `next_cursor` of the
  last answer to read the next part. `next_cursor` is null when no older row
  is left.
- `key`: only the rows with this key. The key of a listed record is unique
  only among the rows of one owner row, so a key can give more than one row.
- `search`: only the rows whose key holds this text, in small or capital
  letters.

A record with no key field takes no `key` and no `search`, and an argument
that the list does not take is a 422.

Druks makes one start action for each workflow that runs `onDemand`. A
workflow with no `onDemand` has no start. For a workflow on a record, the
action is the route
`POST /api/<app>/actions/records/<record>/<row_id>/workflows/<workflow>/start`,
and the run works on that row. For a workflow with no record, it is
`POST /api/<app>/actions/workflows/<workflow>/start`. The tool is
`<app>_start_<workflow>`, with the text "Start research_vendor on a Vendor."
and then the names of the inputs: "Inputs: subject, from, count, brief." Each
account that can use the app can start the workflow, and the run starts as that
account.

The body holds the inputs of the workflow, as in the add. An input that the
call leaves out takes its `default`, a required one too, or else stays empty.
An input that is not required and holds an empty text stays empty. A start that requires
no input takes no body. An input named like a field of the record is never
required and takes no `default`: the row has that field. The start does not
write an input to the row: the run does, in its first checkpoint. A link input takes a key, and a key that names no
row or more than one row is a 422. Druks asks GitHub about each `repository`
value that the start gives, as the add does, and the run gets the name as
GitHub spells it.

Before the start, Druks reads each name of `needs`: the input of the call, or
else the field of the row. A name with a dot, such as `product.profile`, goes
through the link that the call gives, or else through the link of the row. A
value is empty when it is null, an empty text or an empty list; `false` and `0`
are values. A `many` field that lists a record is empty when it lists no row.
When a name is empty, the start is a 422 that names each empty one, and no run
starts. Druks gives `started_at` and `since` to the run, so the start does not
read them. An `id` that names no row is a 404.

A row has one going run of a workflow at a time. A start on a row with a going
run makes a new run that waits, and the feed shows it as scheduled. The new run
takes the place of the run that waited before: right after the start, Druks
cancels that run with the reason "A newer run replaced this run." A run that an
event starts is never replaced, and it replaces no run
([A start by an event](#a-start-by-an-event)). When the going
run ends, the waiting run goes. While a run goes, it is the status of the row,
and an answer to its question goes to it. A start on another row, or of another
workflow on this row, does not wait. The start answers 202 with the id of the
new run, also when it waits:

```json
"0193f1d2-7c4e-7a10-9b5e-3f2a1c8d9e01"
```

`druks init-db` makes and changes these tables. An App file has no migration
files: the command compares the tables in the database with each enabled App
file, after the migrations of Druks and of each Python app. The changes of one
run are one transaction, so a refusal changes no table:

| Change of the file | What `druks init-db` does |
| --- | --- |
| A new record | Makes its table. |
| A new field | Adds its column. |
| A removed field | Keeps the column and its data. The column can be empty and is not unique. Each run logs the column. |
| A removed record | Keeps the table and its data. Each run logs the table. |
| Another type, such as `number` to `text`, or a plain type to `many` | Refuses the change. Put the old type back, or give the field a new name. |
| A field that links another record | Refuses the change. Put the old record back, or give the field a new name. |
| A record field that changes between one value and `many` | Keeps the old column, as for a removed field, and adds the new one. |
| `choices`, or a change between `text`, `markdown`, `slug` and `repository` | Changes nothing, because each is a text column. |
| Another `key` field | Moves the unique rule to the new key. |
| A workflow for a record that had none | Adds `created_at` and `updated_at`, or makes the kept ones required again. Each row with no time takes the time of the change. |

When the rows do not fit a change, such as a new `key` field on a table with
rows, `druks init-db` changes nothing. The error names the app, the record and
the column. Change the rows, or put the file back.

A record cannot take the name of a subject of an installed Python app. Druks
then does not start, and the error names the file and the record.

Druks first runs the check of `druks check manifest` on the folder, as one
installation and without the lint. The check knows the services and the events
of each enabled Python app. When the check refuses a file, Druks does not
start, and the error holds every refusal with its file. Correct the file or
remove it.

An App file cannot take the name of an installed Python app. To turn an App
file off, set `[apps.<name>] enabled = false` in `druks.toml`. See
[Disabled apps and services](configuration.md#disabled-apps-and-services).
Druks reads the folder only when it starts. After you change a file, run
`druks init-db` and restart Druks. When the tables do not match a file, Druks
does not start. See
[The tables of an App file do not match the file](troubleshooting.md#the-tables-of-an-app-file-do-not-match-the-file).

### The home page of an App file

The home page of an App file has one list for each record that a workflow of
the file works on, in the order of the file. Each list shows the rows of its
record, newest movement first, at most 100. A list of a record whose key is a
sign-in shows only the rows of the person who reads it. The list updates
while runs move.

`columns` gives the columns of the list and their order. Each is the name of a
field, or `status`, which shows where the work on the row stands:

```yaml
records:
  - name: Peer
    columns: [repo, status, compared_at]
    fields:
      - {name: repo, type: repository, key: true}
      - {name: comparison, type: markdown}
      - {name: compared_at, type: time}
```

With no `columns`, the list shows the key, then each other field in the order
of the file, then `status`. A `markdown` field has no column, because a cell
holds one line. A record with no key gets a first column that shows the record
name and the id of the row, such as "peer 3". Each cell shows its field:

| Field | Cell |
| --- | --- |
| `text`, `slug`, `repository`, `choices` | The text. |
| `number` | The number. |
| `boolean` | "Yes" or "No". |
| `time` | The time. |
| The key | The key, which opens [the page of the row](#the-page-of-a-row). |
| A record | The key of the linked row. It opens the page of that row when a workflow works on its record. |
| `many` with a record | The number of rows that the field lists. |
| `many` with a plain type | The values, joined by commas. |

An empty value is an empty cell. The title of a column is the `label` of its
field. With no `label`, Druks makes one from the name: it turns each
underscore into a space and capitalizes the first letter, so `compared_at` is
"Compared at". The title of a list is the name of its record. The table of an
`ask` step titles its columns the same way.

Under the list, a form adds a row: "Add Peer". It sends the add action of
the record, with one field for each value of the body of the add, in the
order of the body, as [Install an App file](#install-an-app-file) says. The
label and the `help` of each field are those of the body. A required value is
a required field, except a checkbox, which always sends true or false. A
`default` is the starting value. Each value takes the
field of its type:

| Value | Field |
| --- | --- |
| `text` or `slug` | A text box. |
| `repository` | A text box that shows `owner/name`. |
| `markdown` | A text editor that formats markdown. |
| `number` | A number box with the limits of the value. |
| `boolean` | A checkbox. |
| `time` | A date and a time, in the time zone of the person. |
| `choices` | A select of the choices. |
| A record | A select of the keys of the rows of that record. |
| `many` with a plain type or `choices` | A text box with one value on each line. |
| A service | A select of your own sign-ins to the service. |
| An input with `fields` | A table of rows, with a column for each field. With `many`, "Add row" adds a row up to `maxItems`. With no `many`, the table holds one row at most. An empty cell is null. |

An option of a sign-in shows its login and its email, such as
"ana (ana@example.com)", and sends its login, else its email. When you have
no sign-in to the service, the select is empty and its help says so. Under the
form, a link such as "Connect a Gmail sign-in" opens the sign-in at the
service, and the service sends you back to the home page, where the new
sign-in is an option. Anything you typed in the form before is lost.

When a field of an input with `fields` has `fields` of its own, the list has
no form, because a form cannot hold rows inside a row, and a form that leaves
out a value would make an add that fails. A record with `saves` has no add, so
its list has no form either.

Under the lists, a part "Workflows" holds each workflow of the file with no
`record` that runs `onDemand`, in the order of the file. Each shows:

- its latest run that you may see, with its state and when it started, which
  opens the page of the run, or "No runs yet.";
- a form that starts it, with one field for each input, as the add form has.
  Each field starts with the `default` of its input. Its button is the `label`
  of the workflow, or "Start" and its name. A link connects a sign-in for each
  service that the form asks for. Its second button, Repeat, starts it again
  and again, as [Repeat a workflow from its form](#repeat-a-workflow-from-its-form)
  says.

The part does not update while the run moves. A start reads the page again,
so the new run shows. When the inputs hold rows inside a row, the part says
"Start it from Chat: a form cannot hold its inputs." in place of the form. The
question of an `ask` step of such a run is on the page of the run and on the
Dashboard, because the run has no row.

When the `python` package of the file declares a page at `/`, that page is the
home page instead.

### Repeat a workflow from its form

Each form that starts a workflow also repeats it. The form has two more
fields and a second button, Repeat:

- Repeat: a cron, such as `0 9 * * 1`, in your time zone.
- Report to: a Slack channel, such as `#eng`. The field shows only when Slack
  is connected.

Repeat saves a schedule with the inputs of the form, and starts no run. Start
ignores the two fields. At each time of the cron, Druks calls the start of the
workflow as you, with those inputs, as a schedule that you make in Chat does.
On the page of a row, the repeat works on that row. An optional input that you
leave empty stays empty, so a run on a row reads the field of the row at that
time. Each call checks the `needs`, the repositories and the sign-ins, as a
start does. When Druks skips a call, the reason goes where the runs report.

The runs report in the Slack channel of Report to. The bot and you must both
be members of the channel. With no Report to, Druks makes a chat of its own,
with the name of the workflow as its title. It shows in Chat, and you cannot
write in it. The chat and its reports stay after Stop. Each report is one turn of the Chat Bot, which uses your chat
subscription. With no Chat credential, the report is the error of that turn.

Under the form, a table "Repeats" lists the repeats of the workflow. On the
page of a row, it lists the repeats on that row. It shows the cron, the next
run, where the runs report, and the inputs. You see your own repeats. An admin
sees every repeat, with a column Owner. Pause stops the calls until Resume.
Stop asks first and deletes the repeat. Its runs that already started go on.
To change a repeat, stop it and repeat again. The remove of a row stops the
repeats of the row and of the rows that Postgres deletes with it.

The route of a repeat is the route of the start with `repeat` in place of
`start`, such as `POST /api/<app>/actions/workflows/<workflow>/repeat`. Its
body is the body of the start with `repeat` and `report_to`. It is not a tool:
an agent makes a schedule with `create_schedule`. So the check refuses an
input named `repeat` or `report_to` on a workflow that runs `onDemand`.

### The page of a row

Each row of a record that a workflow of the file works on has a page, at
`/<app>/<record>/<id>`. The key cell of the home page opens it, and so does a
decision on the Dashboard. The title of the page is the key of the row, or the
name of the record and the id of the row for a record with no key. The page
of a row that holds a sign-in opens only for the person who signed in. For
anyone else it says that no such row exists.

The page shows the work of the row in one part that updates while runs move:

- Where the work on the row stands, as the status cell of the home page shows
  it, and then each field of the row with its cell, in the order of the file. A
  link opens the page of the linked row. A `markdown` field shows as formatted
  text under its label.
- The question of an `ask` step that waits on the row, with its answer.
- For each `many` field that lists a record, a table of the rows that it lists,
  in the `columns` of the listed record. A row of a record that no workflow
  works on has no page, so its key opens nothing and it has no `status`.
- The latest ten runs of the workflows of the file on the row, newest first.
  Each opens the page of the run, which shows the whole run.

Under it, a form edits the row when the record has an `editable` field. It has
one field for each value of the edit, as the add form has, and each field
starts with the value of the row. Under that, each workflow of the record that
runs `onDemand` has a form that starts it on the row. Its button is the
`label` of the workflow, or "Start" and its name. Each input starts with its
`default`. An input named like a field starts empty, and a start that leaves
it empty takes the value of the row. A workflow whose inputs hold rows inside a
row has no form. Each form also repeats its workflow on the row, as
[Repeat a workflow from its form](#repeat-a-workflow-from-its-form) says.
Remove asks first, cancels the runs of the row that still go, and opens the
home page.

When the `python` package of the file declares a page with `subject=` for a
record, that page is the page of its rows instead.

### A row that holds a sign-in

A field typed with a service holds one person's sign-in to that service, such
as `gmail`. Only a service that people sign in to can type a field. The field
is the `key` of its record, so each row holds one sign-in and belongs to the
person who signed in:

```yaml
records:
  - name: Mailbox
    fields:
      - {name: account, type: gmail, key: true}
      - {name: label, type: text, editable: true}
```

The check refuses each other shape: a field typed with a service that is no
key, a field, an input or an output typed with such a record, also in a `many`
field, and a `many` field of such a record that lists another record. A row
with a sign-in is shared with nobody, so no other row names it, and it lists no
rows that another person could reach.

A person gives a sign-in by its login or its email at the service, such as
`ana@example.com`, in the add, in an edit of the key and in an input of a
start. Druks compares it with the sign-ins of the caller, with no case, and
keeps the id of the one that matches. The value is never the sign-in of
another person. The add form of the home page lists only the caller's
sign-ins, and links the page that connects a new one, as
[The home page of an App file](#the-home-page-of-an-app-file) says. When no
sign-in matches, the action is a 422 that lists the sign-ins of the caller:

```text
You have no sign-in to gmail as 'bo@example.com'. Connect it in Settings, or give the login or the email of one of your sign-ins: ana@example.com.
```

The column links the sign-in. The row shows itself by the login of the sign-in,
or else by its email: in the answer of the add, on the board and in a 409.
When the sign-in is deleted, Druks deletes the row. A revoked sign-in keeps its
row, so its owner can remove it. A new consent of the same sign-in keeps its
id, so the row shows the login that the sign-in has after it.

Only the owner of the row sees it on the board of its record and on its page,
and only the owner can edit it, remove it and start a workflow on it. For each
other account, the row does not exist: each of these reads and actions is a
404 that names the id. The list action of such a record gives only the rows
of the caller, with the login in place of the sign-in, and takes no `key` and
no `search`. An agent acts as the account that it runs for.

The runs on the row are the owner's too. Each one starts as the owner, so the
account of the run names the owner, also after the row is removed. For each
other account, admins too, the run, its stop, retry and answer, its agent
calls, its documents and its notifications are a 404. An answer to its
question from another account, also from an approver that the question names,
is refused: "Only the person who owns … can answer this run." The lists show
them only to the owner too: the open work of `list_open_subjects`, the
Dashboard, the runs of an agent and the Activity feed. The Activity of a
removed row shows to nobody. The Schedules page, which each person who can use
the app sees, names such a row as `row <id>`, not by the login of its sign-in. A link in a
message names nobody, so its answer is refused too, and the line gives the
page of the run, where the owner answers. A workflow with no record does not
run after a workflow on such a record, because its run would show the values
of the owner to each person who can use the app.

Only a person names a sign-in, so no output is typed with a service, and no
output of a step has the name of the key. An input typed with a service has no
`default` and no `many`. A workflow on such a record has no `onEvent`, its
`onRecordChange` names only its own record, and the record has no `saves`,
because these starts do not run as the owner. A change of the row, a time and
`onWorkflowFinished` start as the owner, because only the owner and the runs of
the owner write the row. A tick of a cron starts each row as its owner. When
Druks refuses the owner, because no team of the owner lists the app, the row
gets no run and one feed line `workflow.not_started` with the reason.

The App file asks for the scopes that the service names for such a field:
`field_scopes` of its sign-in client. A sign-in that Druks connected before
the file asks for them does not have them. Connect it again in Settings.

#### The sign-in in a box

A step gives its box the sign-in of the row when its `secrets` name the key:

```yaml
records:
  - name: Mailbox
    fields:
      - {name: account, type: gmail, key: true}
workflows:
  - name: list_labels
    record: Mailbox
    runs: {onDemand: true}
    steps:
      - name: fetch
        run: 'curl -s -H "Authorization: Bearer $GMAIL" https://gmail.googleapis.com/gmail/v1/users/me/labels'
        secrets: [account]
```

The box holds a placeholder in `GMAIL`, the slug of the service in upper
case, as a chat sandbox holds a sign-in. The secrets proxy puts in a fresh
access token of the sign-in only on requests to the `host` of the service.
The box never holds the refresh token. A `run` step, an `instruction` step
and a Step file each get the sign-in this way. A Step file names its input,
such as `secrets: [account]` with the input `{name: account, type: gmail}`,
and the key of the row gives it.

Only a service that declares a `host` gives a sign-in to a box. Of the
services that Druks ships, `github` does. Its host is `github.com`, so the box
holds the sign-in in `GH_TOKEN`, and git and `gh` use it, as for
[an entry for `github.com`](#customize-the-workspace). Linear, Jira and Slack
declare no `host` yet, so the check refuses a sign-in to them in `secrets`. A
service of your app that declares a `host` and a sign-in works the same way.

Before the box of each step starts, Druks reads the sign-in again, and the
step fails the run in each of these cases, with no box and no other sign-in:

```text
The step 'fetch' of the workflow 'mail.list_labels' did not run. The sign-in to gmail of this row is revoked. Connect it again in Settings, then start the workflow again.
The step 'fetch' of the workflow 'mail.list_labels' did not run. The sign-in to gmail of this row belongs to another person. Only the person who signed in runs a workflow with their sign-in.
The step 'fetch' of the workflow 'mail.list_labels' did not run. The sign-in to gmail of this row does not grant https://www.googleapis.com/auth/gmail.modify. Connect it again in Settings, then start the workflow again.
```

So a sign-in revoked while a run waits at an `ask` fails the next step. A
sign-in revoked after its step read it and before the box asks for the token
gets no token: the box finds no value, and the run's secrets list names the
reason.

The token reaches the service with the whole grant of the sign-in. That grant
is every scope that the apps of the installation ask for the service, not only
the scopes of the field. An agent that reads the mail of a person can read
text that tells it what to do. The host of the service and the grant of the
sign-in are the only limits on what it does with the token, so give a sign-in
only to a step that needs it. The secrets list of a run (`GET
/api/runs/<run>/secrets`) names the vault row that each box got, never a
value, and only the owner of the row reads it. Druks does not remove a token
from the output of a script, so a script must not print the request headers
that a service sends back.

### A run in its repository

A run works in a checkout of its repository, at the commit that it reads when
it starts. Take this workflow:

```yaml
records:
  - name: Site
    fields:
      - {name: repo, type: repository, key: true}
      - {name: summary, type: markdown}
workflows:
  - name: sum_up
    record: Site
    runs: {onDemand: true}
    steps:
      - {name: count, run: 'echo "{\"lines\": $(git rev-list --count HEAD)}"', outputs: [{name: lines, type: number}]}
      - {name: write, instruction: write}
instructions:
  - name: write
    prompt: "Read the code in {{ workspace.repo_path }} and write a summary."
    outputs: [{name: summary}]
```

**The repository of a run.** It is the `repository` field of the record of the
workflow, as the row holds it after the run reads its values. A workflow with
no such field takes its input typed `repository`, as a Workflow file does.
These give no checkout: an empty value, a `many` input, the `repository` field
of a linked row, and a `repository` input of a Step file. A run with no
repository works in an empty work folder.

**The pin.** When the run starts, after it reads its values, Druks reads the
head commit of the default branch of the repository at GitHub, in a checkpoint
of its own. It reads through the GitHub App when the App covers the
repository, and else with no token, which works for a public repository. The
run keeps the repository and the commit: a replay, a retry and a wait at an
`ask` step keep them, and so does a step that writes another repository to the
field. The next run reads the field again. Each run with a repository reads
once at GitHub, also a run whose steps open no box. GitHub answers 60 reads an
hour with no token. A cron tick compares the pin with the head of the
repository, and starts no run when nothing new was pushed, as
[A start by a schedule](#a-start-by-a-schedule) says.

**The checkout.** Before each instruction step and each `run` step, Druks
clones the repository into a new box, with all its history, and moves the
default branch to the pinned commit. Each step gets its own box and its own
clone, so a later step sees no file or commit of an earlier step: a step gives
its work to a later step through its outputs. A step of a Step file that a
`uses` step runs works in the same checkout. A `run` step runs its script in
the checkout, and a prompt reads its path as `{{ workspace.repo_path }}`,
which is empty in a run with no repository. A step with only `value` outputs,
and an `ask` step, open no box.

**The token.** When the GitHub App covers the repository, each box holds a
token that reaches only that repository, and git in an instruction step
commits as the bot of the App. When the App does not cover it, the box holds
no GitHub token, and git clones the public repository with no token. Druks has
no rule for a push.

**When it fails.** The run fails with one of these messages:

| Message | What to do |
|---|---|
| `Druks cannot read the repository 'acme/site'. It does not exist, or it is private and the GitHub App acme-druks is not installed on it. …` | Check the name, or install the App on the repository. Druks reads once and starts no box. |
| `Druks could not read the head commit of the repository 'acme/site': GitHub answered with the status 502. Start the workflow again later.`, or `…: GitHub did not answer. …` | Druks reads four more times before it fails. Start the workflow again later. |
| `The repository 'acme/site' is empty. Push a first commit to it, then start the workflow again.` | Push a first commit. |
| `The commit … that the run pinned is no longer in the repository 'acme/site', for example after a force push. Start the workflow again.` | Start the workflow again, at the new head. |
| `git clone https://github.com/acme/site failed: …` | The step fails with the reason of git. A clone has 600 seconds. |

See also [A run fails at its repository](troubleshooting.md#a-run-fails-at-its-repository).

### A change of a row

A change of a row of the record R starts each workflow of the file that names
R in `onRecordChange`. A workflow on R starts on the changed row. A workflow on
another record starts on each of its rows that link to the changed row: through
a field typed with R, or through a `many` field that lists the changed row. A
link goes one level: a change of a Product does not reach a row that links to a
Peer of that Product. A workflow on R does not start on the rows of R that link
to the changed row through a field of R.

A field changes when its new value differs from the old one. A `many` field
that lists a record changes when a row joins the list, leaves it, or takes
another value in one of its fields. The add, the edit and the remove change
rows as their sections say. A step of a run changes its row when it writes a
field with another value: an output, or an input named like a field. A step
that saves rows in a `many` field changes the row that holds the field when one
of the rows is new, gone or different.

A start by a change gives no inputs. An input named like a field reads the
field, and an optional input is empty. Druks reads the `needs` of the workflow
as the start action does, and a workflow with an empty need gets no run. One
action or one step starts a workflow at most once on a row. A change that a run
makes starts no run of its own workflow, on any row. A run that an action
starts runs as the account that called the action. A run that a step starts
runs as the account of the run that wrote. The step starts it in the
transaction of its write, so the write and the run commit together. A step
that runs again then finds no change and starts nothing, and a replay of the
run starts nothing. Each workflow that a step does
not start gets one feed line in the run that wrote, with its row and its
reason: its empty needs, or why Druks refused the account of the run. The run
goes on.

Know three things when you write `onRecordChange`:

- A change of one row starts a run on each row that links to it. A Product with
  200 Peers starts 200 runs, and Druks has no limit for it. An agent that
  writes a text again rarely writes the same text, so each such write is a
  change.
- A start by a change takes the place of the run that waits on the row, also a
  run that a person started with inputs, but not a run that an event started.
  Druks cancels that run with the reason "A newer run replaced this run."
- The rows that a step saves in a `many` field change the row that holds the
  field, not themselves. A workflow on the listed record starts for them when
  it names the record of the owner in `onRecordChange`.

### A start by a schedule

A cron in `onSchedule`, such as `"0 9 * * *"`, starts the workflow at each
tick. Druks reads the cron in the timezone of the installation, as the cron of
a Python workflow. A workflow on a record starts a run on each row of the
record, in the order of the ids. A workflow with no record runs once at each
tick. The runs start as the default account, and a run on a row that holds a
sign-in as the owner of the row (see
[A row that holds a sign-in](#a-row-that-holds-a-sign-in)). A start that Druks
refuses for the account gets no run: the row gets one feed line
`workflow.not_started` with the reason, and the tick goes on.

A cron in the file repeats for every row. To repeat a workflow for one row or
one set of inputs, see
[Repeat a workflow from its form](#repeat-a-workflow-from-its-form).

A tick gives no inputs. An input named like a field reads the field, and an
optional input is empty, also when it has a `default`. Druks reads the `needs`
of the workflow for each row, as the start action does. A row with an empty
need gets no run, and the tick goes on.

A record with a `repository` field gets a check of the commit at each tick.
Druks takes the newest run of the workflow on the row that did not fail,
whoever started it. A run that a person stopped counts.

- No run, or a run with no pin that finished or stopped: the row starts.
- A run that waits, or works and has not pinned yet: no run. That run pins the
  newest commit when it gets there, so Druks reads nothing at GitHub.
- A run with a pin: Druks reads the head of the default branch at GitHub, as
  the pin does. The row starts when the head or the repository differs from
  the pin, and else the row is unchanged.
- GitHub does not give the head: no run on the row, and the tick goes on. The
  next tick tries again.

A row with an empty repository, and a `repository` field with `many: true`,
start at each tick. See [A run in its repository](#a-run-in-its-repository)
for the pin.

The tick reads the rows and their runs, then reads the heads at GitHub, then
starts the runs in one transaction, so a tick that fails starts no run. A
replay of the tick starts no run again. When Druks stops right after that
transaction commits and before DBOS records it, the replay runs the tick again.
A row with no repository then gets a new run, which waits behind the first. A
row with a repository finds the run that waits, and gets none.

The workflow shows on the Schedules page and in the settings of its app, with
the cron of the file as its default. An operator changes the cron or pauses it
there, as for a Python workflow. Run now starts a tick at once. For each tick of
a workflow on a record, the Schedules page shows the number of rows that the
tick started and did not start, and the number of unchanged rows when a
record with a `repository` field has any. It names each row that the newest tick did not
start, with its empty needs, and each row whose head it could not read, with
the reason. A tick that failed shows no numbers, and its reason is in the log.

Know four things when you write a cron in `onSchedule`:

- A tick starts a run on each row of the record. 200 Peers are 200 runs at each
  tick, or, with a `repository` field, one run for each Peer with a new commit.
  Druks has no limit for it. Run now does the same, and each person
  who can use the app can press it.
- A start by a tick takes the place of the run that waits on the row, also a
  run that a person started with inputs, but not a run that an event started.
  Druks cancels that run with the reason "A newer run replaced this run."
  On a record with a `repository` field, a run that waits keeps its place,
  and the tick starts nothing on the row.
- A row whose `needs` are empty gets no run at the tick. Only the Schedules page
  names it.
- A row whose repository has no new commit gets no run. A workflow about
  issues, not code, on such a record runs only after a push.

The name of a `time` field in `onSchedule`, such as `due`, starts the workflow
once on a row, at the time that the field of the row holds:

```yaml
records:
  - name: Peer
    fields:
      - {name: repo, type: text, key: true}
      - {name: due, type: time, editable: true}
workflows:
  - name: remind_peer
    record: Peer
    runs:
      onSchedule: due
```

- The run starts as the account that wrote the time: the person of the add or
  the edit, or the account of the run whose step wrote it. When the field gets
  back a time that it held before, the run starts as the account that first
  wrote that time. A time field is allowed on a record whose rows hold a
  sign-in.
- A new time moves the start. An empty field or a removed row starts nothing.
- A time that has passed when Druks writes it starts nothing. Give a time with
  its time zone: Postgres reads a time with none in the time zone of the
  database.
- Druks reads `needs` at the time, not when it writes the time. A row with an
  empty need gets no run, and its feed has one line `workflow.not_started` with
  the reason. A start that Druks refuses for the account gets the same line.
- A start at the time gives no inputs, as a tick.
- When Druks is down at the time, the run starts when Druks is back.
- At each start, Druks sets the start of each row that holds a time ahead and
  has no start yet, such as a row that held its time before the file named the
  field in `onSchedule`. The row does not record who wrote the time, so such a
  run starts as the owner of a row that holds a sign-in, else as the default
  account. A row whose time has passed gets no start then.
- A time field starts one run and never repeats. No page lists the starts that
  wait for their time, and an operator cannot pause them. To stop one start,
  empty the field.

### A start after a workflow finishes

When a run of a workflow of a file finishes, Druks starts each workflow that
names it in `onWorkflowFinished`. A workflow of an App file names a workflow of
its own file or a Workflow file. When both have the name, it means the workflow
of its own file. A Workflow file names Workflow files. When a Workflow file
finishes, Druks starts the workflows of each enabled App file and each Workflow
file that name it.

```yaml
workflows:
  - name: score_peer
    record: Peer
    outputs:
      - {name: score, type: number}
    steps:
      - {name: rate, run: rate}
  - name: compare_peer
    record: Peer
    runs:
      onWorkflowFinished: [score_peer]
    needs: [score]
    inputs:
      - {name: score, type: number, optional: true}
    steps:
      - {name: compare, run: compare}
```

Only a run that finishes starts them. A run that fails, or that an operator
cancels, starts nothing. To react to a failure, a person retries the run. A run
that a person stops at an `ask` step starts nothing, because Stop means "do not
go on". A run that ends at an `ask` whose values are all empty finishes, so it
starts them.

A workflow on the record of the finished workflow starts on the row of the
finished run. A workflow with no record starts with no row. When the row is
gone, nothing starts on it.

Each input of the new run with the name of an input or an output of the
finished workflow takes the value of the finished run: the input as the run
read it, or the output that the run wrote. An empty value is left out, and a
step that its `needs` skipped gives no output. An input named like a field of
the record of the new workflow takes nothing from the finished run, because the
new run reads it from the row. An input takes no `default`. Druks reads the
`needs` of the workflow with these inputs, as the start action does. The new run
starts as the account of the finished run.

The finished run starts these runs in its last step, in one transaction. A
replay of the run starts nothing again. When Druks stops after that transaction
commits and before DBOS records the step, the step runs again, and each workflow
gets one more run. A workflow on a record waits behind the first run, and a
workflow with no record runs twice. Each workflow that does not start gets one
feed line `workflow.not_started` in the finished run, with its reason: a value
that does not fit an input, its empty needs, or why Druks refused the account.
For these reasons the finished run stays finished.

The new run has its own entry in the feed, and its run page links the run that
started it. Each run that another run starts keeps that run as its cause: a run
that a change of a row starts, and a run that the Python code of an app starts,
too. A retry keeps the cause.

A run of a file fails before its first step when more than 10 runs are above it
on its chain of causes, and its failure names the limit. The check refuses each
circle of `onRecordChange` and `onWorkflowFinished`, so the limit stops a
straight chain of 12 or more workflows, and a chain through the Python code of
an app.

Know two things when you write `onWorkflowFinished`:

- A workflow can start twice for one run. When `compare_peer` also runs
  `onRecordChange: [Peer]` and `score_peer` writes a field of the Peer, the
  change starts `compare_peer`, and the finish starts it again. The second start
  takes the place of the run that waits, so the row gets at most one more run. A
  workflow with no record has no line: two finishes start two runs that go at
  the same time.
- The check does not compare the type of an input with the input or the output
  of the same name. A value that does not fit shows when the run finishes, as a
  feed line.

### A row that an event saves

A record with `saves` keeps one row for each key that its events give. When a
webhook of Druks publishes an event, Druks saves one row of each record of each
enabled App file that names the event in `saves.onEvent` and whose filters
match, in the order of the records in the file. The filters work as the filters
of [`onEvent`](#a-start-by-an-event), and Druks drops the same three kinds of
event before the filters, so a dropped event saves nothing. A record with
`saves` needs no workflow.

```yaml
records:
  - name: Ticket
    fields:
      - {name: url, type: text, key: true}
      - {name: title, type: text}
      - {name: labels, type: text, many: true}
      - {name: stage, type: text, editable: true}
    saves:
      onEvent:
        ticket.created: {}
        ticket.updated: {}
```

The key of the row is the value of the event with the name of the key field.
When a row has that key, Druks updates it. Else Druks adds the row. Two
deliveries with the same new key make one row: the second one updates it.

Each field with the name of a field of the event takes the value of the event,
read at the top of the event, and else in its `payload`. A field with another
name keeps its value: above, an event never touches `stage`. A name that the
delivery does not have is left out, because two webhooks can declare one event
with other fields. A value that the delivery has is written, also null, an
empty text and an empty list, so an event can empty a field. A link field takes
the key of the linked row, as the add does. A `many` field that lists a record
takes nothing from an event. Druks reads each value as the type of its field
before it compares it, so a time that arrives as a text equals the time that the
row holds. A time with no offset is UTC. Druks writes only the values that differ, and an event that gives
the values of the row changes nothing.

Druks saves no field of the row when the key is empty or does not fit the type
of the key, when Druks cannot read a value as the type of its field (a choice
that is not listed, a text that is too long, a number for a text), or when the
key of a link names no row.
The log then gets one line with the event, the record and the reason. The other
records, the workflows and the Python subscribers still get the event, and the
sender gets a 200.

A new row starts one run of each workflow that runs `onRecordAdd` on the record,
in the order of the file. Each input that is no field of the record takes the
value of the event with its name, when that value is not empty. An input takes
no `default`. A changed row starts the workflows that a change of a row starts;
see [A change of a row](#a-change-of-a-row). Each run starts as the person
behind the event, as a run of `onEvent` does. A workflow that does not start
because a value does not fit an input, because a need is empty, or because
Druks refused the account, is skipped. The saved row then gets one feed line
`workflow.not_started` with the reason, or the log gets the line when no
workflow works on the record. These runs are runs of an add and of a change, so
a run by a change replaces the run that waits on its row. A time that an event
writes to a `time` field sets the timer of each workflow that runs `onSchedule`
on that field. That timer starts its run as the default account.

Druks saves the rows of all records first. It then starts the workflows that
name the event in `onEvent`, so such a workflow finds the row that the same
event added. The rows and the runs are in the transaction of the delivery. When
a subscriber fails, the delivery rolls back, and no row and no run stay.

Know these things when you write `saves`:

- The key is one field. An event whose identity is two fields, such as a pull
  request (`repo` and `pr_number`), has no key to save by.
- An event writes over a field that a person edits or that a step writes, when
  the event has a field of that name.
- An event never removes a row. A person removes a row when a workflow works on
  the record. The next event with that key adds the row again, and the
  `onRecordAdd` workflows start again.
- A workflow that runs `onRecordAdd` on the record and also names the event in
  `onEvent` gets two runs for the event that adds the row. A workflow that names
  the record in `onRecordChange` and the event in `onEvent` gets two runs for an
  event that changes the row.
- When one event saves two records and one links to the other, put the linked
  record first in the file. Else the link names no row yet, and the row is not
  saved.
- `ticket.created` and `ticket.updated` of GitHub have no `author_is_bot` and no
  `author_can_write`, so Druks drops none of them. Each person who can open or
  edit an issue adds a row.
- The check does not compare the type of a field with the value of the event.
  A value that does not fit shows as a log line when the event arrives.
- A record with `saves` that no workflow works on has no remove action and no
  feed.
- The check does not see a save, as it does not see `onEvent`. A workflow whose
  step causes the event that saves its own record starts itself again.

### A start by an event

When a webhook of Druks publishes an event, Druks starts each workflow of each
enabled App file and each Workflow file that names the event in `onEvent`. The
events are those that a webhook declares in `events`;
[GitHub facts](#github-facts) and [Tracker events](#tracker-events) list them. A filter is an equality match: Druks reads
the value of the name at the top of the event, and else in its `payload`. The
workflow starts only when each filter equals its value. An event with no filter
(`{}`) always matches.

```yaml
workflows:
  - name: publish_site
    record: Peer
    runs:
      onEvent:
        repo.pushed: {to_default_branch: true}
    steps:
      - {name: publish, uses: wrangler-deploy-repo}
  - name: note_push
    runs:
      onEvent:
        repo.pushed: {}
    inputs:
      - {name: repo, type: text}
      - {name: paths, type: text, many: true, optional: true}
    steps:
      - {name: note, run: note}
```

Druks drops three kinds of event for each `onEvent`, before the filters, and a
file cannot turn a drop off: an event whose `author_is_bot` is true (a comment of
a bot), an event whose `author_can_write` is false (a comment, a review or a pull
request of a person who cannot write to the repository), and an event whose
`is_fork` is true (a pull request from a fork). An event that does not have the
field is not dropped by it.

A workflow with a record starts on each row whose key equals the value of the
event with the name of the key field. No such row means no run, and nothing is
recorded. An empty value, and a value that does not fit the type of the key,
name no row. The key of a listed record is unique only among the rows of one
owner row, so one event can find more than one row: the workflow starts on each
of them, in the order of their ids. A workflow with no record starts with no
row.

Each input with the name of a field of the event takes the value of the event,
read as a filter name is read. An empty value is left out. An input named like a
field of the record takes nothing from the event, because the run reads it from
the row. Only the `saves` of the record writes a value of an event to a row; see
[A row that an event saves](#a-row-that-an-event-saves). An input takes no
`default`.
Druks reads the `needs` of the workflow with these inputs, as the start action
does.

The run starts as the person behind the event, as a run that a Python
subscriber starts does. When the delivery names no person, the run starts as
the default account. When the person has no Druks account, an app with a team
refuses the start, and an app with no team or a Workflow file starts the run as
the default account.

A workflow that does not start because a value does not fit an input, because a
need is empty, or because Druks refused the account, is skipped. With a row, the
row gets one feed line `workflow.not_started` with the reason. With no row, the
log gets one line with the workflow, the event and the reason. The other
workflows and the Python subscribers still get the event, and the sender gets a
200. A filter that does not match, a dropped event and a key that names no row
leave no line.

A run that an event starts waits its turn on its row: its start replaces no
waiting run, and no later start replaces it, neither a change, a tick, a start at
a time nor the Start action. A retry of such a run keeps its turn. So a row can
have more than one waiting run of a workflow, one for each event, in the order
of the events. In the short time between two of them, the newest waiting run is
the status of the row. A workflow with no record has no line: each event starts
a run that goes at once.

The starts happen in the delivery of the webhook, in its transaction, and the
runs enter the queue when the delivery commits. When a subscriber fails, the
delivery rolls back, no run starts, and the provider sends the delivery again. A
delivery whose key the webhook holds starts nothing. A run that an event starts
has no cause.

Know these things when you write `onEvent`:

- Each event on a row is one run. Twenty pushes are twenty runs, one after the
  other, and Druks has no limit for the line of a row.
- An event with no `author_is_bot`, no `author_can_write` and no `is_fork` is
  never dropped. `ticket.created` and `ticket.updated` of GitHub have none of
  them, so each person who can open or edit an issue on the repository starts
  the workflow, also a person with no Druks account. Druks refuses that person
  when the app has a team. With no team, and in a Workflow file, the run starts
  as the default account. Give the app a team when a stranger must not start its
  runs.
- A push or a label of the bot of Druks itself is not dropped: these events
  have no field that names a bot. A workflow that pushes to the branch that it
  listens to starts itself again, one run at a time on a row.
- When a Python subscriber refuses the person of a delivery, the webhook rolls
  the delivery back and answers 200. The runs and the feed lines of the files in
  that delivery are lost too, and the provider does not send it again.
- The check does not see a start through `onEvent`, and a run that an event
  starts has no cause, so the limit of 10 runs above a run does not count
  across an event.
- The check does not compare the type of an input with the value of the event.
  A value that does not fit shows when the event arrives, as a feed line or a
  log line.
- A row that holds a sign-in gets no check of its owner: the run of the person
  behind the event starts on it.

### A Watcher file

A Watcher file polls a service on a cron and publishes one event for each new
item. Druks runs it only when something takes its event: the `saves` of a
record, the `onEvent` of a workflow, or a Python subscriber. A watcher whose
event nothing takes gives one log line when Druks starts, and it is not on the
Schedules page.

```yaml
apiVersion: druks/v1
kind: Watcher
name: gmail-watch-inbox
watches: gmail
runs:
  onSchedule: "*/5 * * * *"
emits:
  name: gmail.email_received
  fields: [sender, subject, snippet]
shell: python
run: |
  import json, os, sys, urllib.request
  position = json.load(sys.stdin)["position"]
  token = os.environ["GMAIL"]
  ...
  print(json.dumps({"position": newest_id, "events": [{"sender": ..., "subject": ..., "snippet": ...}]}))
```

Each tick of the cron starts one run of the watcher for each vault row that it
polls:

- When people sign in to the service, the tick polls each live sign-in that a
  row holds as the key of a record whose workflow names the event in `onEvent`.
  Each run is the run of the person who signed in, and only that person sees
  it. A sign-in that no row holds is not polled. When a Python subscriber takes
  the event, the tick polls each live sign-in of the service.
- When people do not sign in to the service, the tick starts one run on its
  card, as the default account.

A sign-in has at most one run of the watcher at a time. A tick that comes while
a run still goes starts no second run for that sign-in.

A run gives the script one JSON object on stdin, `{"position": ...}`, with the
position that Druks kept for the watcher and that vault row. The first tick
gives the position null. The script prints one JSON object on stdout, with
exactly two keys:

- `position`: any JSON value, also null. Druks keeps it and gives it back at the
  next tick. The script decides what a position is: Druks never reads it, and it
  keeps no list of the items that it sent.
- `events`: a list, also an empty one. Each item is an object whose keys are
  names in `emits.fields`. A name that an item leaves out is not in the event.

At the first tick, answer the position of now and no events, unless the old
items should arrive. Druks saves the new position and publishes `emits.name`
once for each item, in the order of the list, in one transaction. A run that
fails saves no position and publishes nothing, so the next tick gets the old
position and sends the same items again. When a Python subscriber raises, the
position and the events of that tick roll back too: an item can arrive more
than once, as the delivery of a webhook can.

The script runs on the app server as a process of its own, with no box and no
secrets proxy, as the user that runs Druks. It starts in a new, empty folder.
Its variables are only `PATH` and the secrets of the polled vault row: a
sign-in is one variable, the slug of the service in upper case (`GMAIL`), with
a token that lasts at least the time limit, and a card is each secret field and
each fact as `<SLUG>_<FIELD>`, such as `RESEND_API_KEY`. The values are the real
ones. Write the script with bash and the standard library of Python. An operator
installs a Watcher file and trusts it as a Python app: it can read what the
user of Druks can read.

The run fails, keeps the old position and publishes nothing when the script
exits with a code that is not 0 (the failure shows the end of its stderr), runs
longer than 60 seconds, prints more than 1 MiB, or prints an answer of another
shape. It also fails when the sign-in is revoked or its refresh fails, when the
card holds no key, and when druks.toml turns the service off. The person of the
run gets one notification for the first failure. A run that fails after a
failed run of the same watcher and vault row sends none, until a run passes. A
watcher that does not work shows by its runs: the newest one failed.

The event of a watcher on a sign-in carries `sign_in`, the id of the vault row,
beside the fields of the item. Its items belong to the person who signed in, so
only a workflow on the row of that sign-in takes it: a workflow whose record
has a key typed with the service. The event starts it on the one row whose key
holds that sign-in, as the person who signed in, and the run waits its turn on
its row as each run of `onEvent` does. A Python subscriber of such an event
takes the parameter `sign_in`. The event of a watcher on a card has no
`sign_in`: each record with `saves` and each workflow with `onEvent` takes it as
the event of a webhook. Druks drops an item that has `author_is_bot: true`,
`author_can_write: false` or `is_fork: true`, as it drops such an event of a
webhook.

A watcher belongs to the installation, as a Workflow file does: its kind is
the name of the file. The Schedules page lists it in the group "Watchers", one
row for all its sign-ins. Each account can press Run now; an admin pauses it or
changes its cron there.

Know these things when you write a Watcher file:

- A sign-in is polled while a row holds it. To stop, remove the row or the
  sign-in. A sign-in that its person disconnected is not polled. A sign-in that
  the provider revoked fails one tick with one notification, and Druks revokes
  it at that refresh, so no later tick polls it. When the person connects it
  again, the watcher goes on from the old position.
- To start a watcher from the position null again, give its file another name.
  Druks keeps the position of a removed Watcher file.
- The time limit is 60 seconds, and no key of the file changes it.
- Druks has no limit for the number of items of one tick.

### Python code of an App file

An App file holds no Python. When the app needs code that the file cannot
say, such as a dashboard page or a webhook, the file names one installed
package with `python`:

```yaml
python: acme_reports
```

That package is the package of the app. Druks loads its `pages`,
`workflows`, `webhooks`, `routes` and `subscribers` modules, as it does for a
Python app, and what they declare belongs to the app of the file. The records,
the instructions and the workflows of the file stay in the file.

Before Druks loads the modules of the package, it makes the classes of the
file in the module `<package>.manifest`. This module is only in memory. Code
of the package imports the classes from there:

```python
from druks import ui

from acme_reports.manifest import Report
```

The package registers no app of its own, so it has no `druks.apps` entry
point. The App file is the app. Two App files cannot name one package.

## Declare pages

An app declares its screens in Python and ships no JavaScript. Pages are in
`pages.py`:

```python
from druks import ui


@ui.page("/")
async def reports():
    return ui.Page("Reports", description="Every sweep this install ran.")


@ui.page("/peers/{peer_id}")
async def peer(peer_id: int):
    return ui.Page(title=f"Peer {peer_id}")


@peer.child("/history")
async def peer_history(peer_id: int):
    return ui.Page(title=f"Peer {peer_id} history")
```

`@page` declares a top-level page. `@parent.child` declares a page under it,
one level deep. A page function takes one parameter for each parameter of its
route. A child then inherits its parent's parameters. It needs no return
annotation.

At most one page declares `/`. That page is the one that the app opens on. A
static child renders as a tab on its parent. A parameterized child is a detail
page that a `Link` opens.

The page name is the function name. The page label is that name with its
underscores as spaces. `label=` overrides it.

`App.pages()` enumerates the pages in route-match order: literal segments
before parameters, at every depth. Declaration order never decides a match.

`navigation` names the pages that the appbar shows as subnav tabs, in order.
Each one must be a static top-level page. The tab shows the page's label. An
app then never writes a label twice:

```python
class NightWatch(App):
    name = "night_watch"
    navigation = ["reports"]
```

Druks checks the whole table at boot. Each of these makes the load fail, with
the app name and the exact cause:

- Two landing pages
- Two pages with the same name
- A nested child
- Two routes that match the same request
- A signature that does not match its route
- A navigation entry that is not a static top-level page.

### What pages are for

Pages show data and act on the app's own records. A page or an app setting
does not rebuild the screens or the settings of a service that the app
connects to. The service's own interface does this better.

To change the setup of a connected service, a person asks Druks in chat. The
app's [Bot](#answer-whatsapp-with-a-bot) makes the change through the
service's API. Its tools are the app's routes tagged `bot`.

These belong in Druks:

- The service's card, with its URL and credentials.
- An action on the app's own record, for example a retry of one delivery.

This does not belong in Druks:

- A page or an app setting that edits the service's configuration, for
  example its taxes, users, or templates.

### A page function is a pure read

Druks reruns a page function on the first load, on an event, on a reconnect, on a
manual refresh, and on a retry. Druks guarantees neither the call count nor the
call order. These are the rules.

A page function can:

- Read Druks state
- Read the app's own data
- Read a projection
- Read a read-only external source.

A page function must not:

- Write data
- Start or enqueue work
- Publish an event
- Answer a gate
- Cause an external effect
- Depend on mutable process state.

Write the function so that a second call costs nothing. Do every write in an
operation that the operator triggers.

### Watch a subject

A page, or a named region inside it, declares the subject that it `follows`. Druks
streams that subject through the read side that every app already gets. The
shell rereads the page on each snapshot:

```python
@ui.page("/notes/{note_id}")
async def note(note_id: int):
    found = await Note.get(id=note_id)
    return ui.Page(
        title=f"Note {note_id}",
        blocks=[
            ui.Section(
                title="Your decision",
                name="decision",
                follows=found,
                blocks=[ui.GateControls(found)],
            )
        ],
    )
```

The shell replaces the named region and leaves the rest of the page alone.
Scroll position, focus, and half-filled inputs outside the region then survive.
A region that follows a subject must have a name. That is how the shell finds
it.

`GateControls` takes the subject. The shell shows nothing while the subject
waits on nothing. Otherwise it shows the ask, its options, its context, and its
artifact. It sends the operator's answer. A `GateControls` block must be
inside something that follows a subject. Otherwise an answered gate stays on
screen.

### Let an operator act

A page acts through the app's own routes. Give the route an `operation_id`.
Name that id from an `Action`:

```python
# routes.py
@router.post("/notes", status_code=201, operation_id="write_note")
async def write_note(body: Annotated[str, Body(embed=True)]) -> dict[str, int]:
    note = await Note.create(body=body)
    await Summarize.dispatch(note=note)
    return {"id": note.id}
```

```python
# pages.py
@ui.page("/notes/new")
async def new_note():
    return ui.Page(
        "Write a note",
        blocks=[
            ui.Form(
                title="New note",
                fields=[ui.TextAreaField(name="body", label="Note", is_required=True, rows=3)],
                action=ui.Action(
                    label="Save",
                    operation="write_note",
                    tone="primary",
                    link=ui.Link("Notes", page="notes"),
                ),
            )
        ],
    )
```

The shell resolves the operation to its method and URL. The author then writes
no URL. It sends the action's `arguments` and the field values as one object.
It fills the route's path parameters from that object and posts the rest as the
body. Your route keeps the identity gate. The shell shows the Pydantic and FastAPI
errors of the route on the fields that they belong to.

`confirm` asks the operator before the action runs. When the operation answers,
the action does what it declared. `refresh` reads the page or the region again.
`link` navigates. A `tone` of `danger` marks the action as dangerous on screen.

A form that needs a token uses a `ui.SecretField`:

```python
ui.SecretField(name="token", label="Access token", help_text="From your account settings.")
```

Druks masks it. The password managers of the browser do not get it. After a
successful submit, the field is empty. A refusal shows a fixed line, never the
server's words, because a validation message can quote the token.

The masking protects the screen. Your operation receives the token in plain
text and owns it from there. Keep one secret for each record in an
`EncryptedJsonField` column from `druks.db.fields`. A token that the whole app
shares belongs in `AppSettings` as a `Secret`, where Druks encrypts it and
never returns it to the browser.

Two routes of one app cannot share an `operation_id`. An action that names an
operation that the app does not declare, or a GET route, makes the page read fail. A
GET is a read. An action fills only path parameters and a JSON body. A route
that needs a query parameter answers 422 when the action runs.

### Not in V1

V1 has no `Tabs` block, no accordion, no general modal block, no inline reveal
form, and no general client-state API. Static child pages give tabs. The URL
holds the current one. Use `TableRow.detail` for expandable row text.

`MoneyValue`, `PercentValue`, `DurationValue`, and date and time input fields
have agreed names. Druks adds each one when an app needs it. Ask for one. Do not
build a replacement.

The [Druks UI contract](druks-ui.md) holds the block, value, and field catalog,
actions, and liveness.

## Frontends

An installed app is visible in the dashboard without a custom UI. The shell
reads the installed roster from `/api/apps`. It gives each app an entry in the
Apps sidebar and generic pages. Each subject type gets a board. Each subject
gets a page with its timeline, transcripts, and gate controls. The subject
summary fields form the board row.

No additional declaration is necessary. The shell derives the sidebar label
from `name` (underscores become spaces).

An app that needs full control of its interface ships a frontend instead. A
frontend is the exception, not the ordinary path. Its pages are its own
JavaScript. It declares its own tabs there and leaves `App.navigation` empty.

The scaffold writes no JavaScript and no `dist/`. If the block catalog cannot show
what your app must show, add one. Otherwise add none.

The frontend is an ES module that the shell mounts inside its own document,
below the chrome. The scaffold writes none. An app that chooses this approach creates
`druks_night_watch/dist/` itself. It sends the output of its frontend build there.
The contract uses `shellApi: 1`:

- **Entry module:** `entry.js` exports `shellApi = 1` and `mount(el, ctx)`. The
  function renders into `el` and returns a dispose function. An entry with no
  `mount`, or with a version mismatch, renders a visible error panel in the shell.
- **Context:** `ctx` carries `apiBase` (`/api/<name>`), `navigate(path)` for
  shell-side navigation, `theme.accent`, and `markdown(source)`.
  `markdown(source)` is the shell's own markdown renderer. An app then does not
  bundle one. The app renders in the shell's document. The shell's CSS
  variables then cascade into it. The shell re-broadcasts every location change
  as a `popstate` event while the app stays mounted.
- When `dist/style.css` is present, the shell loads it while it mounts the app.

Build the bundle in Vite library mode. Keep `react`, `react-dom`,
`react-dom/client`, and `react/jsx-runtime` external. The shell import map
resolves them to its copy. Thus, one React instance serves the document.
Bundle other dependencies as usual. To route, read `location.pathname` under
`/<name>/`.

The bundled Druks SPA also has a shared React app registry. To join this shell,
compile the app UI module into the dashboard image. An installed Python wheel
cannot change a built JavaScript bundle. See the
[frontend guide](https://github.com/getdruks/druks/blob/main/frontend/README.md)
for that in-repository path.

## Stable author imports

Import from concern namespaces, not from `druks.durable` or internal modules:

| Namespace | Public names |
| --- | --- |
| `druks.accounts` | `Account`, `AccountKind`, `current_account`, `current_account_id` |
| `druks.apps` | `App`, `AppSettings`, `Choices`, `Secret` |
| `druks.services` | `Service`, `Connection`, `auth`, `Resource`, `ResourceError`, `ServiceConnectError`, `ServiceNotConnectedError`, `OauthClient`, `OauthExchangeError`, `OauthRefreshError` |
| `druks.browser` | `BrowserClient`, `BrowserCommandError`, `BrowserSession`, `BrowserSessionSignedOutError`, `BrowserSessionStatus` |
| `druks.chat` | `Bot`, `BotUser` |
| `druks.workflows` | `Workflow`, `Instruction`, `InstructionOutput`, `Gate`, `YesNo`, `GateTimeout`, `WaitTimeout`, `WaitFailed`, `step`, `task`, `Journal`, `Subject`, `SubjectSummary`, `SubjectStatus`, `OperatorReply`, `RunResponse`, `AgentCall`, `AgentCallResponse`, `AgentCallStatus`, `WorkflowEvent`, `WorkflowError`, `FatalError` |
| `druks.sandbox` | `Sandbox`, `SandboxMcpServer`, `SandboxSecret` |
| `druks.workspaces` | `Workspace`, `RepoWorkspace` |
| `druks.db` | `Model`, `StoredSubject`, `atomic`, `db_session` |
| `druks.db.fields` | `EncryptedJsonField`, `EncryptedTextField`, `Secret`, `SecretsMapping` |
| `druks.exceptions` | `DruksError`, `ObjectNotFound` |
| `druks.schemas` | `Schema` |
| `druks.ui` | `Action`, `Block`, `Callout`, `Card`, `Cards`, `Chart`, `ChartSeries`, `CheckboxField`, `Columns`, `ControlsValue`, `Divider`, `EmptyState`, `Fact`, `Facts`, `Field`, `FileSummary`, `Files`, `Follows`, `Form`, `GateControls`, `Image`, `ImageGallery`, `Link`, `List`, `Markdown`, `Metric`, `Metrics`, `MultiSelectField`, `MultiUploadField`, `NumberField`, `NumberValue`, `Option`, `Page`, `Progress`, `ProgressStep`, `Quote`, `RadioField`, `Section`, `SecretField`, `SelectField`, `Stack`, `StatusValue`, `SubjectStatus`, `Table`, `TableColumn`, `TableRow`, `Text`, `TextAreaField`, `TextField`, `TextValue`, `TimeValue`, `Timeline`, `TimelineItem`, `UploadField`, `Value`, `page` |
| `druks.signals` | `subscribe` |
| `druks.events` | `Event` |
| `druks.files` | `File`, `FileField` |
| `druks.prompts` | `render_prompt` |
| `druks.webhooks` | `Webhook`, `InvalidWebhookError`, `verify_hmac_sha256` |
| `druks.testing` | `run_workflow`, `seed_run`, `seed_call`, `init_db`, `asgi_client`, and the fixtures that the plugin registers |

The root `druks` package deliberately exports only its version.
