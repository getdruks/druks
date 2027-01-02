---
title: "Run state and decisions"
---

Add `GateControls` to a [page or section that follows the subject](/build/ui/live). Use `follows=peer` or set `status=ui.SubjectStatus(peer)` on the page. Druks checks this when it builds the page.

```python
ui.GateControls(peer)
```

The block stays empty until a question, failure or cancellation needs attention. In an App file, the [row page](/build/yaml/rows) shows the question.

The block is for the run that sets the [state](#where-the-work-stands). A link to another run of the same row shows [that run above the other content](/build/yaml/rows#open-a-run).

## Answer a question

The row page and Inbox show the same card. The gate’s label heads the card. The context and artifact appear above the answers. Each question shows its options and recommendation or a text box. A [gate](/build/python/gates) must declare `note` for the note box to appear. In YAML `ask`, **Request changes** opens it.

The dashboard uses the signed-in session for both calls.

1. `GET /api/gates/{run}` reads the question.
2. `POST /api/gates/{run}/answer` submits the answer with the original `parkedAt`. Druks rejects stale answers.

In a package app, the region refreshes in place and removes the answered question.

## Retry a failure

The card shows which workflow stopped, when and why. Open **Technical details** for error codes and logs when available. Cancelled work shows a notice with the time and any reason.

Only failures offer a retry. The viewer needs access to the work and workflow. If a conversation started it, that conversation must still be active. For a workflow of an App file, Druks must also [keep the version of the file](/fix/runs#start-a-failed-run-again) that the run started on.

**Interrupted work can repeat.** [Replay reuses completed checkpoints](/build/recovery). Select the workflow label followed by **again**. The card disappears and the page shows **Working**.

## Where the work stands

```python
ui.TableRow([target.name, ui.SubjectStatus(target, working="auditing")])
```

Druks checks this app’s newest start per workflow. Your oldest unanswered question comes first. Running work takes priority over queued work. Among successes, the latest finish wins, then the latest start.

| Status | What appears |
| --- | --- |
| **Needs you** | An open question. No second line. |
| **Working** | Scheduled or running work. `working` sets the label. During startup, a wait or a script step, the phase or step label replaces it. The next line shows the workflow and elapsed time. |
| **Failed** | Failure or cancellation, with a reason if known. Visible even without retry access. Success clears only that workflow’s failure. |

Otherwise the label is blank. Use `ui.SubjectStatus(lead, default="Idle")` for a fallback. Show a sale only after the [business event](/build/python/events) confirms it.

`finishedAt` holds the last update for completed, failed or cancelled work. Otherwise it is `null`.

## Read current status

`subjects()` lists the `(subject_app, subject_type, subject_id)` identities from all nested `SubjectStatus` and `GateControls` blocks. Druks reads them together.

For [reviews](/build/python/gates), Druks resolves `SubjectStatus` and [`SubjectActivity`](/build/ui/activity) when the dashboard, `get_gate` or a chat agent reads the request. The stored request and Activity entry contain no live status.

## GateControls

```python
class GateControls:
    block: Literal["gate_controls"] = "gate_controls"
    subject: Follows
```

Druks adds the current board `status` when it serves the page.
