---
title: "Input fields"
---

Set `name` to the input key your operation expects. `label` and `help_text` explain the field. Set `is_required=True` to require a value. [File fields](/build/ui/uploads) can show stored files. Secret fields always start empty.

## TextField

```python
class TextField:
    field: Literal["text"] = "text"
    name: str
    label: str
    value: str = ""
    placeholder: str = ""
    help_text: str = ""
    is_required: bool = False
```

## TextAreaField

```python
class TextAreaField:
    field: Literal["text_area"] = "text_area"
    name: str
    label: str
    value: str = ""
    placeholder: str = ""
    help_text: str = ""
    is_required: bool = False
    rows: int = 4
    is_markdown: bool = False
    is_list: bool = False
```

`is_markdown=True` keeps the value as markdown source. A form with
`layout="inplace"` shows that source. In other layouts, the shell renders
formatted text in place. A selection toolbar applies marks, headings, lists, and
links. Submit sends markdown. Read-only `Markdown` blocks use the GFM renderer.

`is_list=True` takes one value on each line. The shell sends the lines as a list
of text, each trimmed, with no blank line. A `value` gives the starting lines,
joined by a newline. An operation that takes a list of numbers receives text,
such as `["3", "4"]`. A Pydantic model in lax mode, the default, reads them as
numbers.

## NumberField

```python
class NumberField:
    field: Literal["number"] = "number"
    name: str
    label: str
    value: float | None = None
    minimum: float | None = None
    maximum: float | None = None
    step: float | None = None
    help_text: str = ""
    is_required: bool = False
```

## DateTimeField

```python
class DateTimeField:
    field: Literal["date_time"] = "date_time"
    name: str
    label: str
    value: AwareDatetime | None = None
    help_text: str = ""
    is_required: bool = False
```

Include a UTC offset in `value`. The operator picks a date and time in their preferred timezone. The shell sends UTC text such as `"2026-12-07T04:00:00.000Z"` or `null` for an empty field.

## SelectField

```python
class Option:
    value: str
    label: str
    group: str = ""
    link: Link | None = None

class SelectField:
    field: Literal["select"] = "select"
    name: str
    label: str
    options: list[Option] = []
    value: str = ""
    help_text: str = ""
    is_required: bool = False
```

```python
ui.SelectField(
    name="repo_id",
    label="Repo",
    options=[
        ui.Option("acme/app", value="12", group="Acme"),
        ui.Option("acme/docs", value="13", group="Acme"),
        ui.Option("beta/api", value="14", group="Beta"),
    ],
    value="12",
    is_required=True,
)
```

Consecutive options with the same nonempty `group` share a heading. `RadioField` and `MultiSelectField` ignore `group`.

In an [in-place form](/build/ui/forms), `link` opens the selected item from its label when nobody is editing.

If the initial `value` matches no option, a required field starts on the first option. An optional field shows a blank choice.

## MultiSelectField

```python
class MultiSelectField:
    field: Literal["multi_select"] = "multi_select"
    name: str
    label: str
    options: list[Option] = []
    value: list[str] = []
    help_text: str = ""
    is_required: bool = False
    is_searchable: bool = False
```

`is_searchable` puts a search box above a long list of options. The shell
filters the options in the browser by their label. Upper and lower case match.
The shell does not reread the page. A hidden option keeps its check. The form
sends every checked option, shown or not.

## RadioField

```python
class RadioField:
    field: Literal["radio"] = "radio"
    name: str
    label: str
    options: list[Option] = []
    value: str = ""
    help_text: str = ""
    is_required: bool = False
```

A `RadioField` in page filters shows one segmented control. In a form it shows radio buttons.

## CheckboxField

```python
class CheckboxField:
    field: Literal["checkbox"] = "checkbox"
    name: str
    label: str
    value: bool = False
    help_text: str = ""
    is_required: bool = False
```

## RowsField

```python
class RowsField:
    field: Literal["rows"] = "rows"
    name: str
    label: str
    fields: list[Cell]
    value: list[dict] = []
    max_rows: int | None = None
    is_many: bool = True
    help_text: str = ""
    is_required: bool = False
```

```python
ui.RowsField(
    name="crates",
    label="Crates",
    fields=[
        ui.NumberField(name="size", label="Size", is_required=True),
        ui.TextField(name="note", label="Note"),
    ],
    max_rows=3,
)
```

Each field defines one column. Nested `RowsField` columns are invalid. Set `value` for the initial rows and `max_rows` to limit additions.

The form submits a list of objects keyed by field name. Empty cells become null. With `is_many=False`, the field accepts one row and sends an object or null. Validation errors identify the column and, for multiple rows, the row number.
