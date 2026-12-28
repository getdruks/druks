---
title: "Choose a component"
sidebarTitle: "Component guide"
---

| Show or collect | Use |
| --- | --- |
| Text, cards and columns | [Layout](/build/ui/layout) |
| Buttons, links and menus | [Controls](/build/ui/controls) |
| Editable values | [Forms](/build/ui/forms) |
| Dated items | [Timeline](/build/ui/progress) or [Calendar](/build/ui/calendar) |
| Work on a subject | [Activity](/build/ui/activity) or [Progress](/build/ui/progress#progress) |
| Run state or a decision | [Run controls](/build/ui/runs) |
| Images and files | [Media](/build/ui/media) |
| Lists, metrics and charts | [Data](/build/ui/data) |
| A formatted value | [Values](/build/ui/values) |
| User input | [Fields](/build/ui/fields) or [files and secrets](/build/ui/uploads) |

Use `from druks import ui`. The reference shows field names and types. Use the existing `ui` classes. For a text block or link, pass the text first.

```python
ui.Text("Three peers answered in the last hour.")
ui.Callout("Notes arrive through the API.", tone="info", title="Waiting for notes")
ui.Link("Open", page="note", arguments={"note_id": "7"})
```

`Metrics` and `Stack` take the list first.

```python
ui.Metrics([ui.Metric("Captured", 12)], title="Counts")
ui.Stack([ui.Text("one"), ui.Divider()], gap="large")
```

Use positional arguments for the label and value of `Metric` and `Fact`. Use named arguments for `Card`, `Section`, `Table`, `Chart`, `Cards` and `Form`.

[JSON and input conversions](/build/ui/serialization)
