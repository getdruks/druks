---
title: "Create a record with a form"
---

This example assumes a `Note` model, a `Summarize` workflow with `dispatch(note=...)` and a `notes` list page. Add a write route in `routes.py`.

```python
from typing import Annotated

from fastapi import APIRouter, Body

from .models import Note
from .workflows import Summarize

router = APIRouter()

@router.post("/notes", status_code=201, operation_id="write_note")
async def write_note(body: Annotated[str, Body(embed=True)]) -> dict[str, int]:
    note = await Note.create(body=body)
    await Summarize.dispatch(note=note)
    return {"id": note.id}
```

In `pages.py`, use the route’s `operation_id` in the form.

```python
from druks import ui

@ui.page("/notes/new")
async def new_note():
    return ui.Page(
        "Write a note",
        blocks=[
            ui.Form(
                title="New note",
                fields=[ui.TextAreaField(name="body", label="Note", is_required=True, rows=3)],
                action=ui.Action(
                    label="Save",
                    operation="write_note",
                    tone="primary",
                    link=ui.Link("Notes", page="notes"),
                ),
            )
        ],
    )
```

Open the form, type a note and select **Save**. The app creates the note, dispatches the workflow and returns to the list. An input error keeps the form open.

[Request and response](/build/ui/submit) · [File and secret fields](/build/ui/uploads)
