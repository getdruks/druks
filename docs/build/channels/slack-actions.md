---
title: "Slack input and actions"
---

Put an `Action` or a `Form` with a submit button at the top level of the [review context](/build/python/gates#request-an-in-app-review). Name a write operation in the run’s app. Druks checks it before the workflow waits.

```python
reply = await self.review(
    context=[
        ui.Facts([ui.Fact("Body", note.body)]),
        ui.Action(label="Archive", operation="archive_note", arguments={"note_id": note.id}),
        ui.Form(
            fields=[ui.TextAreaField(name="body", label="Note", is_required=True)],
            action=ui.Action(label="Write a note", operation="write_note"),
        ),
    ]
)
```

Set `confirm` to ask before the action runs. Each `extra_actions` button submits the same fields. Slack ignores `tone`, `refresh` and `link`. A top-level table without row selection can show a fieldless action alone in a cell.

## Supported inputs

| Field | Slack behavior |
| --- | --- |
| Text, multiline text, number | Text input with field validation |
| Select, multiselect, radio, checkbox | Native control. A required select or radio with no valid initial value starts empty. |
| Date and time, rows, list textarea | Link to the dashboard |
| Secret or upload anywhere in the review | Druks rejects the review. Collect this input on an app page. |

Change-triggered forms and nested actions use links. If any input exceeds [Slack limits](/build/channels/slack), the whole form uses text. Allow at most 2,000 characters per input label and 100 options per select. Radio buttons and checkboxes allow ten options.

## When someone clicks

The Slack user must [link an account](/use/slack). In Chat only the participant can act. Druks rejects past rounds and closed questions. It reads the stored operation and arguments, validates the clicked block’s fields and sends the [form submission](/build/ui/submit) as that account. App permissions still apply.

One action runs at a time per message. A successful response replaces that form, action or table cell with the account and label. **The approval still needs an answer.** On failure only the caller sees the error. Correct the input and try again.

Druks does not retry failed actions. If the server stops after the operation succeeds but before Druks saves the result, the action can run again.
