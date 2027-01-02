---
title: "Run background tasks"
---

Use `@task` for maintenance or work that no caller waits for. Use a [workflow](/build/python/workflows) when you need a subject timeline, agent calls, gates or [operator settings](/build/python/settings#workflow-settings).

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
of a `WorkflowEvent` or of an event that a run announces. Druks notifies those
subscribers inside a step of the run.

As with a workflow, the task's signature is the input contract. Each parameter
carries a type annotation. `enqueue()` validates the parameters and stores JSON. A
task keeps no run row and never shows on the timeline.

Outside a workflow, `enqueue()` puts the task in the queue when the caller's
transaction commits. If the transaction rolls back, the task does not run.

A task has no subject, gate, or operator settings. It cannot make agent calls.
`every=` on a task is a fixed UTC cadence that the code owns. An operator can
change only a workflow schedule, in **Studio → Schedules** or in the app settings.
`retries=` sets retries after the first attempt, both here and on `@step`.
