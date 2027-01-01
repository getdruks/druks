from druks import ui

from druks_field_notes.models import Note


@ui.page("/")
async def notes():
    recent = await Note.list_recent(limit=10)
    return ui.Page(
        "Notes",
        description="Every note this install captured.",
        controls=[
            ui.Action(
                label="Write a note",
                icon="plus",
                operation="write_note",
                tone="primary",
                fields=[
                    ui.TextAreaField(
                        name="body",
                        label="Note",
                        placeholder="Fan noise on rack 3.",
                        is_required=True,
                        rows=3,
                    )
                ],
            ),
            # A header holds an action, a link, or a menu of them.
            ui.Link("Everything at once", page="new_note"),
        ],
        blocks=[
            ui.Section(
                name="recent",
                title="Recent",
                count=len(recent),
                blocks=[
                    ui.Cards(
                        cards=[
                            ui.Card(
                                title=f"Note {note.id}",
                                description=note.gist or "Waiting for its gist.",
                                blocks=[ui.Text(note.body)],
                                controls=[
                                    ui.Link("Open", page="note", arguments={"note_id": note.id})
                                ],
                            )
                            for note in recent
                        ],
                        empty=ui.EmptyState(
                            "No notes yet",
                            description="Write one and its gist appears here.",
                            controls=[
                                ui.Link(
                                    "Write a note", page="new_note", tone="primary", icon="plus"
                                )
                            ],
                        ),
                    )
                ],
            ),
        ],
    )


@notes.child("/recent")
async def recent_notes():
    recent = await Note.list_recent(limit=3)
    summarized = [note for note in recent if note.gist]
    return ui.Page(
        "Recent notes",
        controls=[
            ui.Menu(
                "New note",
                [
                    ui.Action(
                        label="Quick note",
                        operation="write_note",
                        fields=[ui.TextField(name="body", label="Note", is_required=True)],
                    ),
                    ui.Link("Open full page", page="new_note"),
                ],
            )
        ],
        blocks=[
            ui.Stack(
                [
                    ui.Metrics(
                        [
                            ui.Metric("Captured", len(recent)),
                            ui.Metric(
                                "Summarized",
                                len(summarized),
                                description="Notes an agent has read.",
                            ),
                        ]
                    ),
                    ui.Columns(
                        [
                            ui.Facts(
                                [
                                    ui.Fact("Body", note.body),
                                    ui.Fact("Captured", ui.TimeValue(note.created_at)),
                                ],
                                title="Latest",
                                missing=[] if note.gist else ["Gist"],
                                fill=ui.Link(
                                    "Open note", page="note", arguments={"note_id": note.id}
                                )
                                if not note.gist
                                else None,
                            )
                            for note in recent[:1]
                        ]
                    ),
                    ui.Table(
                        title="Notes",
                        columns=[
                            ui.TableColumn("Note"),
                            ui.TableColumn("Gist"),
                            ui.TableColumn("State"),
                            ui.TableColumn("Captured", align="end"),
                        ],
                        rows=[
                            ui.TableRow(
                                [
                                    ui.TextValue(
                                        f"Note {note.id}",
                                        link=ui.Link(page="note", arguments={"note_id": note.id}),
                                    ),
                                    ui.StatusValue(
                                        "summarized" if note.gist else "waiting",
                                        tone="success" if note.gist else "warning",
                                    ),
                                    ui.SubjectStatus(note, working="summarizing"),
                                    ui.TimeValue(note.created_at),
                                ]
                            )
                            for note in recent
                        ],
                        empty=ui.EmptyState("No notes yet."),
                    ),
                    ui.List([note.body for note in recent], title="Bodies"),
                ]
            )
        ],
    )


@ui.page("/notes/new")
async def new_note():
    return ui.Page(
        "Write a note",
        blocks=[
            ui.Callout("An agent writes its gist.", tone="info", title="One line is enough"),
            ui.Divider(),
            ui.Form(
                title="New note",
                description="What did you see?",
                fields=[
                    ui.TextAreaField(
                        name="body",
                        label="Note",
                        placeholder="Fan noise on rack 3.",
                        is_required=True,
                        rows=3,
                    )
                ],
                action=ui.Action(
                    label="Save",
                    operation="write_note",
                    tone="primary",
                    link=ui.Link("Notes", page="notes"),
                ),
            ),
        ],
    )


@ui.page("/notes/{note_id}", subject=Note)
async def note(note_id: int):
    found = await Note.get(id=note_id)
    return ui.Page(
        f"Note {note_id}",
        status=ui.SubjectStatus(found),
        parents=[ui.Link("Notes", page="notes")],
        description=found.gist or "Waiting for its gist.",
        blocks=[
            ui.Form(
                layout="inplace",
                title="Details",
                fields=[
                    ui.TextAreaField(name="body", label="Note", value=found.body, is_required=True),
                    # Nobody edits who wrote the note, so it is a fact of the form.
                    ui.Fact("Written by", found.written_by or ""),
                ],
                action=ui.Action(
                    label="Save", operation="edit_note", arguments={"note_id": found.id}
                ),
            ),
            ui.Card(
                title="Gist",
                description=found.gist or "Waiting for its gist.",
                controls=[
                    ui.Action(
                        label="Clear the gist",
                        operation="clear_gist",
                        arguments={"note_id": found.id},
                        tone="danger",
                        confirm="Clear this note's gist? An agent has to read it again.",
                    )
                ],
            ),
            # The region follows the note, so answering the gate refreshes it and
            # the controls go away.
            ui.Section(
                title="Your decision",
                name="decision",
                follows=found,
                blocks=[ui.GateControls(found)],
            ),
        ],
    )


@note.child("/history")
async def note_history(note_id: int):
    found = await Note.get(id=note_id)
    return ui.Page(
        f"Note {note_id} history",
        blocks=[
            ui.SubjectActivity(found),
            ui.Timeline(
                [ui.TimelineItem(when=found.created_at, title="Captured")], title="This note"
            ),
            ui.Chart(
                kind="bar",
                title="Length in characters",
                categories=["Note", "Gist"],
                series=[
                    ui.ChartSeries(
                        label="Characters",
                        points=[len(found.body), len(found.gist) if found.gist else None],
                    )
                ],
            ),
            ui.Progress("Summarized", completed=1 if found.gist else 0, total=1),
            ui.Link("Everything druks did about this note", subject=found),
        ],
    )
