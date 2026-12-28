---
title: "Get a typed answer from an agent"
---

Declare an instruction on your app class. The operator chooses the CLI, model, billing account and effort in **Settings → Instructions**. Your app can set a `timeout` in seconds.

```python
from druks.apps import App
from druks.schemas import InstructionOutput
from druks.workflows import Instruction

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

## Limit tool access

**Plugins and MCP servers are enabled by default.** Disable them for untrusted input such as email or web pages. This example assumes a separate `TriageOutput` contract.

```python
triage = Instruction(
    prompt="night_watch/triage.md",
    contract=TriageOutput,
    include_plugins=False,
    include_mcp=False,
)
```

A workflow that sets `steps_reuse_sandbox = True` keeps its sandbox from one
agent call to the next while the calls need the same secrets. A call that needs
other secrets [gets a fresh sandbox](/build/python/secrets). An
MCP server brings a secret. To keep one sandbox, give such a workflow
instructions that all include MCP servers, or none that do.

## Call the instruction

Call the instruction inside a [workflow](/build/python/workflows).

```python
result = await NightWatch.write_report(repo=repo, findings=findings)
```

Druks renders the prompt with the current workflow, workspace, and supplied
context. It resolves the instruction's harness, model, and login in one place.
It refuses a call that has no login, before any sandbox work. Then it
provisions or attaches a sandbox, runs the CLI, validates the structured
output, and records the call.

## Follow-up calls and retries

Claude Code, Codex and OpenCode can continue the last completed session for the same instruction, even on a new sandbox. Each call records its own cost. For an independent conversation, start another run. Other CLIs start a new session each time.

Druks retries an invalid answer once. The agent gets the reason and a request to correct the output. An interrupted call can repeat work. Preserve important results outside the sandbox, such as on a pushed branch. An [`after_agent` hook](/build/python/hooks) works in the existing sandbox.

## Save the result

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

If an agent produces a file, use [`File` and `FileField`](/build/python/files). The
contract declares the file. Druks transports and serves it. The app can keep its
stable reference on an app row.
