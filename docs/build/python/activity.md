---
title: "Publish activity"
---

The [Field Notes example](https://github.com/getdruks/druks/tree/main/backend/tests/druks-field_notes) saves a note summary and publishes it to Activity. Its instruction output defines both the artifact and the event.

```python
from druks.schemas import InstructionOutput

class GistOutput(InstructionOutput):
    gist: str

    def to_artifact(self) -> dict[str, str]:
        return {"kind": "markdown", "title": "Gist", "content": self.gist}

    def to_event(self) -> dict[str, str]:
        return {"topic": "gist.prepared", "summary": self.gist}
```

The workflow asks the operator to review the summary. It announces approval only after it saves the approved summary.

```python
from druks.workflows import Workflow, step

from druks_field_notes.app import FieldNotes
from druks_field_notes.models import Note

class Summarize(Workflow):
    subject = Note

    async def run_multistep(self) -> None:
        note = await self.subject
        operator_note = ""
        while True:
            result = await FieldNotes.summarize(note_body=note.body, operator_note=operator_note)
            reply = await self.review()
            if reply.action == "approve":
                break
            operator_note = reply.note
        await self.save_gist(result.gist)
        await self.announce("note.gist_approved")

    @step
    async def save_gist(self, gist: str) -> None:
        note = await self.subject
        await note.save_gist(gist)
```

The operator answers the review from the dashboard. Druks records the accepted work,
each saved result, each request, and each validated reply. It also records a
terminal failure. Authors supply no routing IDs, timestamps, sessions, or event
rows. See [Activity facts](/build/python/events#activity-facts-and-signals) for the ownership rules.
