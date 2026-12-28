---
title: "Request another agent turn"
---

In `hooks.py`, register an `after_agent` function to request one more turn. This example assumes your app declares `write_report` and `critic` and uses a [repository workspace](/build/python/workspace).

```python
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
from druks.workspaces import RepoWorkspace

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

Druks runs hooks in registration order and joins their text. The next turn is final.

`Instruction.get` first loads the class of the app that owns the id. `hooks.py` can then
name an instruction of an app that Druks did not load yet. An unknown id
raises `ObjectNotFound`.

A hook runs inside the step of the hooked call. An instruction that a hook
calls records its own call and artifact. It always runs in the sandbox of the
hooked agent, on the checkout as that agent left it. It can thus use only the
secrets of that sandbox: give both instructions the same provider and billing.
A call that needs another secret raises `WorkflowError`.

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
| OpenCode | it calls `submit_result`, or ends without it after two reminders | the next message in the session |
