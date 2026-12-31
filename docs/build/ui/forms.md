---
title: "Show and edit a form"
sidebarTitle: "Forms"
---

Put [inputs](/build/ui/fields) and read-only [facts](/build/ui/data#facts) in `Form.fields` in display order. A fact stays visible during editing. Druks never sends it to the operation.

## Edit in place

For a stored `Note` with a body and author, return the same page for reading and editing. Define [`edit_note` as a write operation](/build/ui/submit#request).

```python
@ui.page("/notes/{note_id}", subject=Note)
async def note(note_id: int):
    found = await Note.get(id=note_id)
    return ui.Page(
        f"Note {note_id}",
        blocks=[
            ui.Form(
                layout="inplace",
                title="Details",
                fields=[
                    ui.TextAreaField(name="body", label="Note", value=found.body),
                    ui.Fact("Written by", ui.TextValue(found.written_by or "")),
                ],
                action=ui.Action(
                    label="Save", operation="edit_note", arguments={"note_id": found.id}
                ),
            ),
        ],
    )
```

**Edit** adds `edit=1` to the URL and replaces values with inputs. **Cancel** or a successful **Save** removes it. Other query values stay. Leave `edit` out of the page signature.

Use one `layout="inplace"` form per page, including nested blocks. Set `submit="button"`. The buttons appear in the page header.

- **Add a row** — Give the action a `link`. The inputs and facts open in one card in field order. Short fields can share a line on wide screens. Success opens the link.
- **Edit a row** — Omit `link`. Long text and files get individual cards. Empty cards and secrets stay hidden until editing.

## Form options

```python
class Form:
    block: Literal["form"] = "form"
    title: str = ""
    description: str = ""
    fields: list[Field | Fact] = []
    action: Action
    extra_actions: list[Action] = []
    submit: Literal["button", "change"] = "button"
    layout: Literal["stack", "prose", "row", "inplace"] = "stack"
```

Leave the action’s own `fields` empty. Each `extra_actions` button submits the same form.

| Layout | Use |
| --- | --- |
| `stack` | Inputs in order |
| `prose` | A first `TextField` for the title, then the body |
| `row` | One labeled property |
| `inplace` | Add or edit a row from the page header |

`submit="change"` sends on selection or when a text input loses focus. Omit confirmation and extra actions.
