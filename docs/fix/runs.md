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

## Start a failed run again

**Try again** starts a new run from the step that failed and keeps the results of the steps before it. A run of a manifest file goes on with the version of the file that it started on. Druks keeps that version for 30 days after the failure. Later it can refuse the retry. Then continue on the current file or start the workflow again.

## Continue on the current file

If the file caused the failure, retrying repeats it. Continue the run on the corrected file instead. This also works for a run that waits for a person.

1. Correct the file and [save or install it](/operate/install-files).
2. Open the run and select **Continue on the current file**. For a run on a record of an App file, use the [`continue_run` tool](/connect/tools).
3. Druks opens the new run. Check that it goes on from the step where the old run stopped.

The new run keeps the results of the completed steps. **It does the step where the run stopped again, from its start, and can repeat its external actions.** A [`forEach` step](/build/yaml/uses) starts each of its workflows again. A waiting run becomes `cancelled`, and the new run asks the question again.

You can change the prompt, script or condition of a completed step, but that step does not run again. Druks refuses to continue if the file changed in one of these ways, and names the difference.

- A completed step is gone, or has another name, position or kind.
- A new step comes before a completed step.
- The outputs of a completed step do not fit its saved result.
- The workflow has a new input.

After a refusal, start the workflow again.

A run that a [`uses` step](/build/yaml/uses) started cannot continue alone, so its page has no button. If the run that started it failed, continue that run. If that run still waits, answer the question of the run that it started.

## The workflow changed

- **“The file of the workflow changed while it worked.”** The run started before an upgrade to a Druks that keeps the files of each run, and its file changed since. [Continue on the current file](#continue-on-the-current-file) or start a new run.
- **“Druks … cannot run the version of … that this run started on.”** The message gives the reason. For example, the records of the App file changed too, or a newer Druks refuses the old file. Continue on the current file or start a new run.
- **“The code of the workflow changed while it worked.”** Replay found a different step at the same position. Compare the recorded and current step names. **Try again** uses the new code from that step and keeps earlier results. Every five minutes, Druks checks for these failures from the past day that nobody has retried.

## The result is not JSON

**“The workflow … did its work, and it returned a value that is not JSON.”** Every step of the run finished. Only its return value is refused, with the code `result_not_json`. Change the entry method of the [Python workflow](/build/python/workflows) to return `None`, a Pydantic model or a JSON value. Install the corrected app, then select **Try again**. Druks runs the last step again and keeps the results of the steps before it. In a workflow with `run()`, that step is all the work.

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
