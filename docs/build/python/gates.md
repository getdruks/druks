---
title: "Wait for a decision"
---

A gate pauses work for a reply. Its fields define the reply. Keep `name` stable so waiting runs can identify the gate.

## Request an external review

Your app supplies `notifier` and `review_url`.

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

Call `wait()` in `run_multistep()`. Set `ttl_seconds` to override the [14-day deadline](/use/approvals).

```python
reply = await ApproveReport.wait(
    input_request={
        "presentation": "external",
        "label": "Review the night-watch report",
        "url": review_url,
    }
)
```

Druks checkpoints `on_wait()` and releases the sandbox. The external system resumes the run with `answer()`.

```python
await ApproveReport.answer(
    repository,
    workflow=Sweep,
    action="approve",
    note="Ship it.",
)
```

The subject, workflow and gate identify the waiting run. Missing, answered and expired gates raise an error.

## Request an in-app review

For a workflow with a [subject](/build/python/subjects), `self.review()` offers `approve` and `request_changes`.

```python
reply = await self.review(questions=report.questions, context=review_context)
```

Supply text or a list of `druks.ui` blocks for optional context.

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

The dashboard renders UI blocks. [Slack](/build/channels/slack-actions) and [Teams](/build/channels/teams) use controls where possible and [text](/build/channels/text) otherwise. Use only writes from the same app. Secret fields, uploads and `GateControls` fail validation anywhere in the context. Druks resolves `SubjectStatus` and [`SubjectActivity`](/build/ui/activity) on each read.

With context, `request_changes` can omit answers and a note. Include the context in the next draft.

A subjectless workflow needs a custom gate with `on_wait()` or `input_request`. Druks rejects invisible waits.

## Choose the approver

Only the named account can answer, even when an admin started the run. Use a username with app access. Druks [notifies](/use/notifications) that person directly. A step can read the name from [app settings](/build/python/settings).

```python
decision = await self.review(context=draft, approver="jo")
```

Use `decision.note` for revisions. Pass `approver="jo"` **every round**. The [revision loop](/build/python/activity) leaves the reviewer open. The [refund example](/build/yaml/python) names one.

Without `approver`, anyone with app access can answer on shared work. Only the run account or an admin can answer a subjectless request. Owner-only runs stay private.

Druks sets `answered_by`. Never pass it to `answer()`. External replies, notification links and unlinked Slack clicks can leave it empty. A public number’s admin uses the bot admin account.

## Ask a yes or no question

```python
from druks.workflows import YesNo

reply = await YesNo.wait(input_request={"presentation": "in_app", "label": "Keep this quote?"})
if reply.action == "yes":
    ...
```

To direct the question to one person, include `approver` in `input_request`.
