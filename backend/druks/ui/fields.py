from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import AwareDatetime, Discriminator

from druks.schemas import Schema

if TYPE_CHECKING:
    from .blocks import FileSummary, Link


class Option(Schema):
    value: str
    label: str
    # Empty: a flat choice. Set: the shell nests this option in an ``<optgroup>``.
    group: str = ""
    # The page of what the option names. While nobody edits an in-place form, the chosen
    # option shows as this link.
    link: "Link | None" = None

    def __init__(self, label: str, **data):
        super().__init__(label=label, **data)


class PageField(Schema):
    """What every field shares. ``field`` names its kind on the wire. The shell sends the
    operator's answer under the key ``name``."""

    field: str
    name: str
    label: str
    help_text: str = ""
    is_required: bool = False
    # No ``value`` here: a secret has none. A field with nowhere to hold a value cannot
    # send a stored secret to the browser.


class TextField(PageField):
    field: Literal["text"] = "text"
    value: str = ""
    placeholder: str = ""


class TextAreaField(PageField):
    field: Literal["text_area"] = "text_area"
    value: str = ""
    placeholder: str = ""
    rows: int = 4
    # The value is markdown source. The shell renders it as formatted text.
    is_markdown: bool = False
    # Each line is one value. The shell sends the lines as a list, trimmed, with no
    # blank line, and shows a ``value`` with one value on each line.
    is_list: bool = False


class NumberField(PageField):
    field: Literal["number"] = "number"
    value: float | None = None
    minimum: float | None = None
    maximum: float | None = None
    step: float | None = None


class DateTimeField(PageField):
    """A date and a time. The operator picks them in their own time zone, and the
    shell sends the time in UTC as ISO text. A ``value`` holds its offset, because
    the browser would read a time with none in its own zone."""

    field: Literal["date_time"] = "date_time"
    value: AwareDatetime | None = None


class SelectField(PageField):
    field: Literal["select"] = "select"
    options: list[Option] = []
    value: str = ""


class MultiSelectField(PageField):
    field: Literal["multi_select"] = "multi_select"
    options: list[Option] = []
    value: list[str] = []
    # A search box over the options, for a list too long to scan.
    is_searchable: bool = False


class RadioField(PageField):
    field: Literal["radio"] = "radio"
    options: list[Option] = []
    value: str = ""


class CheckboxField(PageField):
    field: Literal["checkbox"] = "checkbox"
    value: bool = False


class UploadField(PageField):
    """One file that the operator picks. The shell stores it through the platform and
    submits its id, so the operation takes a plain string. ``value`` is the file that the
    field holds. The shell does not send it again, and it sends null when the operator
    removes it."""

    field: Literal["upload"] = "upload"
    value: "FileSummary | None" = None
    # The file dialog uses this filter, for example "image/*" or ".csv,.tsv". It narrows
    # the choices. It does not validate the bytes.
    accept: str = ""


class MultiUploadField(PageField):
    """Several files that the operator picks. The shell stores each file and
    submits their ids, so the operation takes a plain list of strings. ``value`` is the
    files that the field holds. The shell lists them with the files that the operator
    picks, and submits the id of each file that the list still has."""

    field: Literal["multi_upload"] = "multi_upload"
    value: "list[FileSummary]" = []
    # The file dialog uses this filter, for example "image/*" or ".csv,.tsv". It narrows
    # the choices. It does not validate the bytes.
    accept: str = ""


class SecretField(PageField):
    """One secret that the operator gives: a token or a key. It has no ``value``, so a
    page cannot send a stored secret back to the browser."""

    field: Literal["secret"] = "secret"


Cell = Annotated[
    TextField
    | TextAreaField
    | NumberField
    | DateTimeField
    | SelectField
    | MultiSelectField
    | RadioField
    | CheckboxField
    | UploadField
    | MultiUploadField
    | SecretField,
    Discriminator("field"),
]


class RowsField(PageField):
    """A table of rows that the operator fills, one column for each of ``fields``. The
    shell sends a list of objects, each with the values of one row under the names of
    its fields, and sends an empty cell as null. With ``is_many`` false the field
    holds at most one row, and the shell sends that row as an object, or null when
    there is none. A row holds no rows, so a column is never a ``RowsField``."""

    field: Literal["rows"] = "rows"
    fields: list[Cell]
    value: list[dict] = []
    max_rows: int | None = None
    is_many: bool = True


Field = Annotated[Cell | RowsField, Discriminator("field")]
