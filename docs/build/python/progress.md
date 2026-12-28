---
title: "Report progress"
---

Call `report()` with a list of `druks.ui` blocks when the status changes.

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
[text form](/build/channels/text). Every block must have a text form.
`report` thus raises `NoTextFormError` for a `Form`, an `Action`, or a
`GateControls` anywhere in the blocks, before it saves anything.

Replay reuses a completed `report()` checkpoint. If a worker stops after Slack accepts a post but before Druks saves the result, a retry can post twice.

[Channel delivery and limits](/build/channels/status)
