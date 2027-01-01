---
title: "A run failed or repeated"
---

**Before retrying, check the destination for changes.** An interrupted step can repeat an external action.

| State | What to check |
| --- | --- |
| `failed` | Read the error, last agent call, transcript and stderr. |
| `cancelled` | Check which person or app stopped the run. |
| `orphaned` | The DBOS workflow row is missing. Preserve the database and verify the database URL. Do not edit the state or try to resume. |

If the record was deleted, Druks cannot start that run again. Check the record before you retry.

## The workflow changed

- **“The file of the workflow changed while it worked.”** On startup, Druks cancels live runs whose App, Workflow or Watcher file changed the workflow or removed it. The starting chat receives the cancellation. Start a new run. This check excludes Python workflows and scheduled file workflows without a record.
- **“The file of a workflow that called this workflow changed while it worked.”** Druks also [stopped the unfinished calls](/build/yaml/uses#stop-a-workflow). Start the caller again.
- **“The code of the workflow changed while it worked.”** Replay found a different step at the same position. Compare the recorded and current step names. **Retry** uses the new code from that step and keeps earlier results. Every five minutes, Druks checks for these failures from the past day that nobody has retried.

## The result is not JSON

**“The workflow … did its work, and it returned a value that is not JSON.”** Every step of the run finished. Only its return value is refused, with the code `result_not_json`. Change the entry method of the [Python workflow](/build/python/workflows) to return `None`, a Pydantic model or a JSON value. Install the corrected app, then select **Retry**. Druks runs the last step again and keeps the results of the steps before it. In a workflow with `run()`, that step is all the work.

## A repository step failed

Druks reads the [repository head](/build/yaml/repository) at startup and uses that commit for each checkout.

| Error | Action |
| --- | --- |
| Repository missing or private | Check the name and [GitHub App access](/services/github). |
| GitHub App does not cover the repository | Install the App on this repository or remove `github.write` if the step only reads. |
| Cannot read the head commit | Druks made five attempts. Try later. |
| Empty repository | Push the first commit. |
| Commit missing after a force push | Start a new run to use the current head. |
| `git clone` failed | Read the Git error. The timeout is 600 seconds. |

## Repeated work or stale settings

[Recovery](/build/recovery) reuses completed checkpoints, including settings read inside them. Start a new run to apply changes to those steps.

By default, starting the same workflow for the same item returns its active run ID. Wait for it to finish or cancel it before starting again. [Queued workflows](/build/yaml/queries#queued-starts) can accept another start.
