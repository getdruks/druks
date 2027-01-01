---
title: "Write a Python workflow"
---

The parameters of `run()` or `run_multistep()` are the workflow input. Druks
builds a Pydantic model from their annotations and validates the call to
`start()`.

Use `run()` for one durable operation. The [generated app](/writing-an-app) includes this example in `workflows.py`.

```python
from druks.workflows import Workflow

class Echo(Workflow):
    async def run(self, message: str) -> str:
        return message
```

Return `None`, a Pydantic model or a JSON value. Druks keeps the result of each run as JSON. An app does not load, and `druks check app` says why, when an entry method is annotated to return only something else, such as a database row. An annotation that also allows a JSON value, such as `Repository | None` or `list[Repository]`, passes the check. If the run then returns a row, it does its work and [fails with `result_not_json`](/fix/runs#the-result-is-not-json).

If completed operations require independent recovery, use `run_multistep()`.
Also use it for a workflow that waits on a [gate](/build/python/gates). This example assumes a [Repository subject](/build/python/subjects), your own `scanner` module and the [report instruction](/build/python/instructions).

```python
from druks.workflows import Workflow, step

from . import scanner
from .app import NightWatch
from .models import Repository

class Sweep(Workflow):
    subject = Repository

    async def run_multistep(self, repo: str) -> None:
        findings = await self.scan(repo)
        await NightWatch.write_report(repo=repo, findings=findings)

    @step
    async def scan(self, repo: str) -> list[str]:
        return await scanner.scan(repo)
```

Keep `@step` off both entry methods. Druks checkpoints `run()` as one step. In `run_multistep()`, put side effects in separate `@step` methods.

A direct instruction call in `run_multistep()` gets its own checkpoint, `<kind>.agent.<instruction id>`. Each pass through a [revision loop](/build/python/activity) can reuse the same name. To distinguish two different tasks using one instruction, name each call.

```python
found = await Vendors.discover(step="scout", record=record)
more = await Vendors.discover(step="enrich", record=record)
```

Named checkpoints use `<kind>.step.<step>`. The name leaves the prompt and session unchanged. Supported agents continue the instruction’s previous session. Inside `@step` or `run()`, calls share the caller’s checkpoint and reject `step=`.

[What repeats after a restart?](/build/recovery)
