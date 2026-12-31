---
title: "How Druks converts UI values to JSON"
---

Druks adds a type label to each block, field and value. For `ui.Text("Ready")`, the dashboard receives this object.

```json
{"block": "text", "text": "Ready"}
```

JSON field names use camelCase. For example, `alternative_text` becomes `alternativeText`.

## Input conversions

| Field | Python input | Druks converts it to |
| --- | --- | --- |
| `Page.follows`, `Section.follows`, `Link.subject`, `GateControls.subject`, `SubjectStatus.subject`, `SubjectActivity.subject` | a subject | `Follows` |
| `TextValue.image`, `UploadField.value` | a `druks.files.File` | `FileSummary` |
| `Files.files`, `MultiUploadField.value` | `druks.files.File` objects | `list[FileSummary]` |
| `Metric.value`, `Fact.value`, `TableRow.cells`, `List.items` | a `str` | `TextValue` |
| `Metric.value`, `Fact.value`, `TableRow.cells`, `List.items` | an `int` or a `float` | `NumberValue` |
| `Metric.value`, `Fact.value`, `TableRow.cells`, `List.items` | a `Value` | the same value |

A `str`, an `int`, or a `float` is the short form of a value. The short form
gets the defaults of its `Value`. A `TextValue` then has no description and no
link. A `NumberValue` has no unit and a neutral tone.

For anything more, give the `Value` itself. A number must be finite. Druks
refuses a `bool`, because Python counts it as a number and a reader does not.

## Discriminators

A discriminator tells the dashboard which type to render. Use `block` for a page block, `value` for a formatted value and `field` for an input field.

```python
Block = Annotated[
    Text | Markdown | Quote | Section | Card | Cards | Callout | Divider
    | EmptyState
    | Link | Action | Form | Timeline | Calendar | Progress | SubjectActivity | Image | Video | Files
    | GateControls | Chart | ImageGallery | Metrics | Facts | Table | List
    | Stack | Columns,
    Discriminator("block"),
]

Value = Annotated[
    TextValue | NumberValue | StatusValue | SubjectStatus | TimeValue | ControlsValue,
    Discriminator("value"),
]

Cell = Annotated[
    TextField | TextAreaField | NumberField | DateTimeField | SelectField
    | MultiSelectField | RadioField | CheckboxField | UploadField | MultiUploadField | SecretField,
    Discriminator("field"),
]

Field = Annotated[Cell | RowsField, Discriminator("field")]
```

An unknown discriminator fails validation. The shell identifies the app and block.
