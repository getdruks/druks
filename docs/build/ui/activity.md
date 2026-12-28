---
title: "Show activity for a subject"
sidebarTitle: "Subject activity"
---

Use `ui.SubjectActivity` on a page or in a [review](/build/python/gates). Pass the subject and an optional limit from 1 to 200. The default is 200.

```python
ui.Card(title="What happened", blocks=[ui.SubjectActivity(note, limit=3)])
```

Druks loads the newest entries first each time it serves the page or reads the review. The stored block contains no history. With no entries, the reader sees **Nothing happened yet.**

Entries show manual starts, questions, answers with notes and failures. To add a workflow result, include a Markdown `summary` in the [event](/build/python/events).

```python
await self.announce("note.printed", summary="Sent to the printer.")
```

The reader sees the time, workflow label and summary. An event without a summary adds no line.
