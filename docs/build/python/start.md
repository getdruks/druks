---
title: "Start, replace or stop a run"
---

Call `start()` from a [route](/build/python/routes) or a workflow body. Keep starts out of `@step` methods and [workflow event subscribers](/build/python/events#subscribe-to-a-signal). Both run inside steps. For automatic starts between YAML workflows, use [`onWorkflowFinished`](/build/yaml/after).

Supply the [subject](/build/python/subjects) instance and the workflow inputs. Here `Sweep` declares `subject = Repository` and accepts `repo`.

```python
run_id = await Sweep.start(subject=repository, repo=repository.full_name)
```

Pass `subject=None` for a workflow without a subject. Each subject can have one active run per workflow kind. By default, a duplicate start returns the active run ID, even across accounts. [Queued workflows](/build/yaml/queries#queued-starts) can accept another start.

Outside a workflow, a start enters the queue when the caller’s transaction commits. A rollback discards it. Duplicate starts in that transaction also return the same ID.

## Which account runs the work?

| Source | Account |
| --- | --- |
| Browser | Authenticated account |
| [Webhook](/build/python/webhooks) that identifies a person | That person, even if the dispatcher supplies `account_id` |
| Other dispatcher | Explicit `account_id` or the default account for unattended starts |

Druks requires an account with [app access](/operate/teams). A forbidden start returns 403 through a route. In a subscriber of a request’s signal, it starts nothing and leaves a line in the `worker` log.

A chat’s agent needs its person’s confirmation to start a workflow. If a route publishes a signal and a Python subscriber starts the workflow, call `await Sweep.require_start_confirmation()` in the route before it publishes. Otherwise Druks refuses that start, and the `worker` log has an error with the signal and the workflow. Druks asks by itself for a [Workflow file](/build/yaml/events) that the signal starts.

Read `self.account` or `self.account_id` inside the workflow. A parked run keeps its account. Subscription billing uses that account’s subscription. Each call records either `subscription_id` or `api_key_provider`. Disconnecting clears the credential and preserves billing history.

## Replace or stop

Call `replace()` with the start arguments from `run_multistep()` outside any step to cancel the active run and start another one. To cancel without replacement, use `await Sweep.cancel(repository)`. An inactive subject needs no action.

Raise `FatalError` for a deliberate failure. A subclass can set a stable `code`. Unexpected exceptions fail the run and propagate to DBOS.
