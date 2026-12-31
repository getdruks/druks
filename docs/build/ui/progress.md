---
title: "Timeline and progress"
---

## Timeline

```python
class TimelineItem:
    when: AwareDatetime
    title: str
    description: str = ""
    status: StatusValue | None = None
    link: Link | None = None

class Timeline:
    block: Literal["timeline"] = "timeline"
    title: str = ""
    items: list[TimelineItem] = []
```

Give `when` a time zone offset. Druks sorts entries from oldest to newest at full timestamp precision. Entries with identical timestamps keep their input order. The reader sees local dates and times. Set `link` to open a page from the title. Reuse these items in a [calendar](/build/ui/calendar).

## Progress

```python
class ProgressStep:
    label: str
    status: StatusValue

class Progress:
    block: Literal["progress"] = "progress"
    label: str
    completed: float | None = None
    total: float = 1.0
    steps: list[ProgressStep] = []
```

Supply a positive `total` and a `completed` value between zero and `total`, or choose a different display below.

| Shape | Declaration |
| --- | --- |
| determinate | `completed` set, `steps` empty |
| indeterminate | `completed` unset, `steps` empty |
| staged | `steps` set |

A `Progress` that gives both `completed` and `steps` is a validation error. So is
a value outside those ranges, or a value that is not a number.

The dashboard exposes measured and indeterminate progress as an accessible progress bar. For staged work, screen readers announce the state of each step in a named group.
