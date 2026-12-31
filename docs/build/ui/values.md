---
title: "Formatted values"
---

The `value` field identifies the [display type](/build/ui/serialization). A value renders the same way in
`Facts`, `Metrics`, `List`, and `Table`.

## TextValue

```python
class TextValue:
    value: Literal["text"] = "text"
    text: str
    description: str = ""
    link: Link | None = None
    image: FileSummary | None = None
```

`link` opens another page. `description` adds a second line below the text. Pass a stored file as `image`, for example `ui.TextValue("Acme", image=logo)`. The dashboard shows a [thumbnail](/build/ui/media#thumbnails) or file type icon. Empty cells reserve the same space.

## NumberValue

```python
class NumberValue:
    value: Literal["number"] = "number"
    number: float
    unit: str = ""
    tone: Literal["neutral", "active", "success", "warning", "danger"] = "neutral"
```

Use a `tone` for counts that signal a problem. Keep other numbers `neutral`.

## StatusValue

```python
class StatusValue:
    value: Literal["status"] = "status"
    label: str
    tone: Literal["neutral", "active", "success", "warning", "danger"] = "neutral"
    link: Link | None = None
```

Set the displayed text in `label`. Reserve `active` for work in progress. Use `link` to open the related page.

## SubjectStatus

```python
class SubjectStatus:
    value: Literal["subject_status"] = "subject_status"
    subject: Follows
    working: str = "Working"
    default: str = ""
    status: dict | None = None
```

Use `ui.SubjectStatus(target, working="auditing")`. Druks fills the [current status](/build/ui/runs) when it serves the page or reads a review request.

## TimeValue

```python
class TimeValue:
    value: Literal["time"] = "time"
    when: AwareDatetime | None
    empty: str = ""
```

Pass a time with an offset or `None` for `when`. The dashboard shows a relative time and a tooltip with the exact time. For `None`, it shows `empty`.

```python
ui.TimeValue(target.last_audit_at, empty="never")
```

## ControlsValue

```python
class ControlsValue:
    value: Literal["controls"] = "controls"
    controls: list[Action | Link] = []
```

A `ControlsValue` puts actions and links in a cell, a fact, or a list item.
Druks checks them like any other control. `refresh="region"` needs a named
Section. An unknown operation makes the page fail.
