"""The shape of the six kinds of manifest file: Agent, App, Workflow, Step, Service and
Watcher. A model decides only what one file can decide by itself. It does not resolve
a name that points to another part."""

import hashlib
import math
import re
from datetime import UTC, datetime
from typing import Annotated, Literal

import jinja2
import pydantic
import yaml
from jinja2 import nodes
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Discriminator,
    JsonValue,
    TypeAdapter,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic.alias_generators import to_camel
from pydantic_core import PydanticCustomError

from druks.mcp.constants import HEADER_NAME_PATTERN
from druks.models import snake_name
from druks.registry import service_registry

from . import constants
from .contracts import StoredFile
from .exceptions import ManifestError


def named(pattern: str, fix: str) -> AfterValidator:
    def check(name: str) -> str:
        if not re.fullmatch(pattern, name):
            raise PydanticCustomError("name", "'{name}' {fix}", {"name": name, "fix": fix})
        return name

    return AfterValidator(check)


def at_least(least: int) -> AfterValidator:
    def check(number: int) -> int:
        if number < least:
            raise PydanticCustomError(
                "number",
                "The number {number} is below {least}. Give {least} or more, or remove the number.",
                {"number": number, "least": least},
            )
        return number

    return AfterValidator(check)


def refuse_a_limit_above_the_largest(limit: int) -> int:
    if limit > constants.LARGEST_LIMIT:
        raise PydanticCustomError(
            "limit",
            "The limit {limit} is above {largest}, the largest limit that Druks takes. "
            "Give a smaller limit, or remove the limit.",
            {"limit": limit, "largest": constants.LARGEST_LIMIT},
        )
    return limit


def refuse_a_limit_that_is_no_number(limit: float) -> float:
    if limit != limit or abs(limit) == math.inf:
        raise PydanticCustomError(
            "limit",
            "The limit {limit} is no number that a value can reach. Give a number such as "
            "0 or 1.5, or remove the limit.",
            {"limit": str(limit)},
        )
    return limit


def refuse_a_name_twice(parts: list) -> list:
    names = [part.name for part in parts]
    for name in names:
        if names.count(name) > 1:
            raise PydanticCustomError(
                "name_twice",
                "The name '{name}' is here twice. Give one of the two another name.",
                {"name": name},
            )
    return parts


def keep_each_once(names: list[str]) -> list[str]:
    return list(dict.fromkeys(names))


_CAPITALS = [
    "API",
    "URL",
    "ID",
    "CRM",
    "VAT",
    "PDF",
    "AI",
    "SMS",
    "FAQ",
    "SEO",
    "CSV",
    "IBAN",
    "CV",
    "HR",
]
_TIME_WORDS = {
    "starts",
    "ends",
    "send",
    "start",
    "end",
    "finish",
    "publish",
    "post",
    "visit",
    "call",
    "follow up",
    "ship",
    "pay",
    "run",
    "expire",
    "sign",
    "close",
    "open",
}
_HEAD_ENDS = {
    "of",
    "for",
    "to",
    "from",
    "with",
    "without",
    "in",
    "on",
    "at",
    "by",
    "about",
    "after",
    "before",
    "under",
    "per",
    "that",
    "who",
    "which",
    "whose",
    "when",
    "where",
    "not",
    "awaiting",
    "waiting",
    "due",
}
_UNCHANGED = {
    "news",
    "staff",
    "equipment",
    "information",
    "feedback",
    "data",
    "series",
    "media",
    "hardware",
    "software",
}
_IRREGULAR = {"person": "people", "child": "children", "man": "men", "woman": "women"}


def without_group(name: str) -> str:
    return re.sub(r"^[Ss]\d{2}[-_ ]+(?=.)", "", name)


def _service_words() -> dict[str, str]:
    # Names can mention a service that this installation has not loaded.
    words = {"github": "GitHub", "gitlab": "GitLab", "linkedin": "LinkedIn", "youtube": "YouTube"}
    for service in service_registry.declared():
        if service.title.lower() == service.slug:
            words[service.slug] = service.title
    return words


def make_label(name: str, *, app: bool = False) -> str:
    """Write a manifest name as a label. Only an app name takes title case."""
    name = without_group(name)
    services = _service_words()
    for service in services.values():
        if service in name:
            name = name.replace(service, service[:1] + service[1:].lower())
    words = (
        re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name)
        .replace("_", " ")
        .replace("-", " ")
        .lower()
        .split()
    )
    fixed = services | {word.lower(): word for word in _CAPITALS}
    small = {"and", "or", "of", "to", "for", "the", "a", "in", "on"}
    return " ".join(
        fixed.get(word, word.capitalize() if not index or app and word not in small else word)
        for index, word in enumerate(words)
    )


def in_sentence(label: str) -> str:
    first = label.partition(" ")[0]
    if any(letter.isupper() for letter in first[1:]) or first in _service_words().values():
        return label
    return label[:1].lower() + label[1:]


def _plural(word: str) -> str:
    lower = word.lower()
    if lower in _IRREGULAR:
        plural = _IRREGULAR[lower]
        return plural.capitalize() if word[0].isupper() else plural
    if lower in _UNCHANGED or lower.endswith("s") and not lower.endswith(("ss", "us", "is")):
        return word
    if re.search("[^aeiou]y$", lower):
        return word[:-1] + "ies"
    if lower.endswith(("s", "x", "z", "ch", "sh")):
        return word + "es"
    return word + "s"


def choice_label(choice: str) -> str:
    """Keep the capitals that the author wrote."""
    words = choice.replace("_", " ").replace("-", " ")
    if words.lower() == "vip":
        return "VIP"
    return words[:1].upper() + words[1:]


TypeName = Annotated[
    str,
    named(
        constants.RECORD_NAME,
        f"is not a type. Use {', '.join(constants.TYPES)}, or the name of a record or a service.",
    ),
]
RecordName = Annotated[
    str,
    named(
        constants.RECORD_NAME,
        "is not the name of a record. Use letters, digits and underscores, and start "
        "with a letter, such as PeerRepo.",
    ),
]
PoolName = Annotated[
    str,
    named(
        # A name of one word can be a path of the API, such as /api/workflows/events.
        r"[a-z][a-z0-9]*(-[a-z0-9]+)+",
        "is not a pool name. Use at least two lowercase words with hyphens "
        "between them, such as wrangler-deploy-repo.",
    ),
]
Slug = Annotated[
    str,
    named(
        r"[a-z][a-z0-9_]*",
        "is not a slug. Use lowercase letters, digits and underscores, such as cloudflare.",
    ),
]
AGENT_SLUG_PATTERN = r"[a-z0-9]+(-[a-z0-9]+)*"
AgentSlug = Annotated[
    str,
    named(AGENT_SLUG_PATTERN, "is not the slug of an agent. Give a slug such as release-manager."),
]
WorkflowAgent = Annotated[
    str,
    named(
        AGENT_SLUG_PATTERN + r"|\{\{\s*(workflow|record)\.[a-z][a-z0-9_]*\s*\}\}",
        "is not the slug of an agent or a single read. Give a slug such as release-manager, "
        "or read one agent as {{ workflow.<input> }} or {{ record.<field> }}.",
    ),
]
ServiceCall = Annotated[
    str,
    named(
        r"[^.]+\..+",
        "is not a call. Write the slug of the service, a dot and the name of a call of its client.",
    ),
]


def split_read(read) -> tuple[str, list[str]]:
    """The root and field names of a direct read. A template must have only that read."""
    match read:
        case nodes.Template(body=[nodes.Output(nodes=[expression])]):
            read = expression
    path = []
    while True:
        match read:
            case (
                nodes.Getattr(node=read, attr=name)
                | nodes.Getitem(node=read, arg=nodes.Const(value=str() as name))
            ):
                path.insert(0, name)
            case nodes.Name(name=root):
                return root, path
            case _:
                return "", []


def refuse_a_value_of_the_run(name: str) -> str:
    # An ``ask`` step gives ``workflow.answers`` too.
    if name in constants.FACTS | {"answers"}:
        raise PydanticCustomError(
            "reserved_name",
            "An input or an output cannot take the name '{name}'. Druks gives each run "
            "the value workflow.{name}. Give it another name.",
            {"name": name},
        )
    return name


# An input and an output are values of the run under ``workflow``. A field inside
# their ``fields`` is not, so it keeps the plain ``Slug``.
ValueName = Annotated[Slug, AfterValidator(refuse_a_value_of_the_run)]
# Only a top-level package: Python finds a package under another package only after it
# runs the code of the one above, and the check runs no code of an app.
PackageName = Annotated[
    str,
    named(
        r"[A-Za-z_][A-Za-z0-9_]*",
        "is not the name of a top-level package. Name one installed package with no "
        "dot, such as acme_reports.",
    ),
]
HeaderName = Annotated[
    str,
    named(
        HEADER_NAME_PATTERN.pattern,
        "is not the name of an HTTP header. Give a name with no space and no colon, "
        "such as X-Api-Key.",
    ),
]
Shell = Literal["bash", "python"]


class Part(BaseModel):
    """One part of a manifest file. A key is camelCase, and a part refuses a key that
    the format does not have. A part converts no value: it refuses ``key: "yes"``,
    because the format takes true or false there."""

    model_config = ConfigDict(extra="forbid", alias_generator=to_camel, strict=True)


class Entry(Part):
    """What a field, an input and an output share."""

    name: Slug
    type: TypeName | None = None
    label: str | None = None
    help: str | None = None
    many: bool = False
    choices: list[str] = []
    # A text with no character is no value, and a list with no item is a value.
    max_length: (
        Annotated[int, at_least(1), AfterValidator(refuse_a_limit_above_the_largest)] | None
    ) = None
    max_items: (
        Annotated[int, at_least(0), AfterValidator(refuse_a_limit_above_the_largest)] | None
    ) = None
    minimum: Annotated[int | float, AfterValidator(refuse_a_limit_that_is_no_number)] | None = None
    maximum: Annotated[int | float, AfterValidator(refuse_a_limit_that_is_no_number)] | None = None

    @property
    def is_typed(self) -> bool:
        """Whether the entry says what it holds, so that it needs no other part of
        that name to give its type."""
        return bool(self.type or self.choices)

    @property
    def uses_choice_label(self) -> bool:
        return bool(self.choices)

    def get_label(self, record_name: str = "") -> str:
        if self.label:
            return self.label
        name = self.name
        if self.type == "boolean":
            name = name.removeprefix("is_") or name
        label = make_label(name)
        if self.type == "time":
            label = label.removesuffix(" at").removesuffix(" on")
            if record_name and label == make_label(record_name):
                return "When"
            if label.lower() in _TIME_WORDS:
                return f"{label} time"
        return label

    @model_validator(mode="after")
    def refuse_choices_of_a_type_with_no_text(self) -> "Entry":
        if self.choices and self.type in constants.TYPES_WITH_NO_TEXT:
            raise PydanticCustomError(
                "choices_with_no_text",
                "'{name}' has 'choices' and the type '{type}'. Each choice is a text, and "
                "a value of that type is none. Remove 'choices', or remove 'type'.",
                {"name": self.name, "type": self.type},
            )
        return self

    @model_validator(mode="after")
    def refuse_many_of_a_single_type(self) -> "Entry":
        contents = {
            "user": "one user of Druks",
            "guest": "one guest",
            "file": "one file",
            "approval": "one approval",
        }
        if self.many and self.type in contents:
            raise PydanticCustomError(
                "many_of_a_single_type",
                "'{name}' has the type '{type}' and 'many'. A value of the type '{type}' "
                "holds {held}. Remove 'many'.",
                {"name": self.name, "type": self.type, "held": contents[self.type]},
            )
        return self

    @model_validator(mode="after")
    def refuse_a_limit_that_nothing_reads(self) -> "Entry":
        is_number = self.type == "number"
        holds_text = bool(self.type) and self.type not in constants.TYPES_WITH_NO_TEXT
        limits = [
            ("minimum", self.minimum, is_number, "a value of the type 'number'"),
            ("maximum", self.maximum, is_number, "a value of the type 'number'"),
            ("maxLength", self.max_length, holds_text and not self.choices, "a text"),
            ("maxItems", self.max_items, self.many, "a 'many' value"),
        ]
        for limit, value, is_read, reader in limits:
            # A limit of 0 is a limit, so only None means none.
            # ast-grep-ignore: rule-2
            if value is not None and not is_read:
                raise PydanticCustomError(
                    "unread_limit",
                    "'{name}' has '{limit}', and Druks reads it only for {reader}. Remove "
                    "'{limit}'.",
                    {"name": self.name, "limit": limit, "reader": reader},
                )
        # ast-grep-ignore: rule-2
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise PydanticCustomError(
                "minimum_above_maximum",
                "'{name}' has the minimum {minimum} above the maximum {maximum}, so no "
                "number fits. Correct one of the two.",
                {"name": self.name, "minimum": self.minimum, "maximum": self.maximum},
            )
        return self


class Field(Entry):
    """A field of a record. A field with ``choices`` or ``title: true`` needs no ``type``.
    It holds text. The field with ``status: true`` holds the word that a row shows as
    its state while no workflow gives it one. The file field with ``image: true`` holds
    the picture that a list shows before the title of the row. A field with ``hidden: true``
    is for the steps: a page shows it only where the file names it, such as in ``columns``.

    A field with ``count``, ``sum``, ``max`` or ``median`` is a counted field: a number
    that Druks counts over rows when it reads, and that no table holds. The key gives the
    path to the rows or to the number of each row. ``where`` keeps the rows that match,
    and ``days`` the rows that Druks added in the last days of that number. The
    ``fields`` of the app are counted fields too.

    A field that holds accounts of a service can have ``preview``. The shell then draws
    each account as the service shows it, such as a post. ``preview`` names the fields of
    the record that fill each input of the drawing, as ``Service.preview_inputs`` lists
    them. The first of these fields with a value fills the input."""

    key: bool = False
    title: bool = False
    is_status: bool = pydantic.Field(False, alias="status")
    is_image: bool = pydantic.Field(False, alias="image")
    is_hidden: bool = pydantic.Field(False, alias="hidden")
    editable: bool = False
    covers: list[Slug] = pydantic.Field([], alias="of")
    preview: dict[Slug, Annotated[list[Slug], pydantic.Field(min_length=1)]] = {}
    count: str = pydantic.Field("", min_length=1)
    sum: str = pydantic.Field("", min_length=1)
    max: str = pydantic.Field("", min_length=1)
    median: str = pydantic.Field("", min_length=1)
    where: dict[Slug, JsonValue] = {}
    days: Annotated[int, at_least(1)] = 0

    @property
    def uses_choice_label(self) -> bool:
        return self.is_status or super().uses_choice_label

    @property
    def count_keys(self) -> set[str]:
        return self.model_fields_set & {"count", "sum", "max", "median"}

    @property
    def count_key(self) -> str:
        """How a counted field counts: the one of ``count``, ``sum``, ``max`` and
        ``median`` that it has."""
        [key] = self.count_keys
        return key

    @property
    def is_counted(self) -> bool:
        return bool(self.count_keys)

    @property
    def holds_one_plain_value(self) -> bool:
        """Whether the field holds one text, number, true or false, or time. The line
        under a number of ``metrics`` reads such a field by its name."""
        return not self.many and (self.type or "text") in (
            "text",
            "markdown",
            "slug",
            "repository",
            "agent",
            "number",
            "boolean",
            "time",
            *service_registry.list_granted_account_services(),
        )

    @property
    def path(self) -> str:
        """The path of a counted field, as the file gives it."""
        return self.count or self.sum or self.max or self.median

    def find_count_path(
        self, holder: "Record | None", records: dict[str, "Record"]
    ) -> tuple[list["Record"], "Field | None"]:
        """The records that the path of a counted field visits, and the field that it
        ends at, if it names one. ``holder`` is the record that holds this field, and
        None for a field of the app. A path that starts at a list of the row leaves
        ``holder`` out. Raise ``ManifestError`` for a path that names nothing, for a
        ``sum``, a ``max`` or a ``median`` that ends at no number, and for a ``count``
        that ends at a ``many`` field."""
        names = self.path.split(".")
        visited = []
        record = holder

        if names[0] in records:
            record = records[names.pop(0)]
            visited.append(record)
        elif not holder:
            raise ManifestError(f"'{self.path}' starts at no record. Start with a record name.")

        last_field = None
        for index, name in enumerate(names):
            field = record.fields_by_name.get(name)

            if field and field.many and field.type in records:
                record = records[field.type]
                visited.append(record)
            elif field and visited and index == len(names) - 1:
                last_field = field
            else:
                raise ManifestError(
                    f"'{name}' in '{self.path}' names no list of '{record.name}'. "
                    "Follow a 'many' field that lists a record, or end at a field of that record."
                )
        if not self.count and (not last_field or last_field.type != "number" or last_field.many):
            raise ManifestError(
                f"'{self.path}' gives no single number per row. End at a field of type 'number'."
            )
        if self.count and last_field and last_field.many:
            raise ManifestError(
                f"'{self.path}' gives no single value per row. End at a field that holds one value."
            )
        return visited, last_field

    def get_where_value(self, name: str, holder: "Record | None") -> "JsonValue | Field":
        """What the filter ``name`` of a counted field compares with: the value as the
        file gives it, or the field of ``holder``, the record that holds this field, that
        the text reads as ``{{ record.<field> }}``. Raise ``ManifestError`` for another
        text with ``{{``."""
        value = self.where[name]
        if type(value) is not str or "{{" not in value:
            return value
        if not holder:
            raise ManifestError("The app has no row. Give a value without a template.")
        try:
            root, path = split_read(jinja2.Environment().parse(value))
        except jinja2.TemplateSyntaxError as error:
            raise ManifestError(f"{error.message}. Correct the template.") from error
        fields = holder.fields_by_name
        if root != "record" or len(path) != 1 or path[0] not in fields:
            raise ManifestError(
                f"'{value}' is not one read of a field of '{holder.name}'. Write only one "
                "read, as {{ record.<field> }}."
            )
        return fields[path[0]]

    @model_validator(mode="after")
    def refuse_a_wrong_count(self) -> "Field":
        if not self.is_counted and not self.model_fields_set & {"where", "days"}:
            return self
        if len(self.count_keys) != 1 or self.type != "number":
            raise PydanticCustomError(
                "counted_number",
                "Give a counted field 'type: number' and one of 'count', 'sum', 'max' or 'median'.",
            )
        for key in ("editable", "key", "title", "many", "choices", "minimum", "maximum"):
            if key in self.model_fields_set:
                raise PydanticCustomError(
                    "counted_option",
                    "Druks counts '{name}' when it reads. Remove '{key}'.",
                    {"name": self.name, "key": key},
                )
        return self

    @property
    def is_required(self) -> bool:
        return self.key

    @property
    def fields(self) -> list["Value"]:
        """A field of a record holds no fields of its own, as a value can."""
        return []

    def takes_event_value(self, records: dict[str, "Record"]) -> bool:
        """Whether an event can give this field a value."""
        if self.is_counted:
            return False
        return self.type not in ("user", "file", "approval") and not (
            self.many and self.type in records
        )

    def model_post_init(self, context: object) -> None:
        if self.title and "type" not in self.model_fields_set:
            self.type = "text"

    @model_validator(mode="after")
    def refuse_no_type(self) -> "Field":
        if not self.is_typed:
            raise PydanticCustomError(
                "no_type",
                "The field '{name}' has no type. Give it a 'type', or 'choices' for a text "
                "with a few values.",
                {"name": self.name},
            )
        return self

    @model_validator(mode="after")
    def refuse_guest_options(self) -> "Field":
        if self.type == "guest":
            for option in ("key", "editable", "choices"):
                if getattr(self, option):
                    raise PydanticCustomError(
                        "guest_option",
                        "Druks fills the guest field '{name}'. Remove '{option}'.",
                        {"name": self.name, "option": option},
                    )
        return self

    @model_validator(mode="after")
    def refuse_a_wrong_approval(self) -> "Field":
        if self.type == "approval":
            if not self.covers:
                raise PydanticCustomError(
                    "empty_approval",
                    "The approval covers no field. Name at least one field in 'of'.",
                )
            if self.key or self.editable:
                raise PydanticCustomError(
                    "editable_approval",
                    "An approval cannot be a key or an editable field. "
                    "Remove 'key' and 'editable'.",
                )
        elif self.covers:
            raise PydanticCustomError(
                "of_without_approval",
                "Only an approval takes 'of'. Remove 'of' or give the field the type 'approval'.",
            )
        return self

    @model_validator(mode="after")
    def refuse_a_key_with_many(self) -> "Field":
        if self.key and self.many:
            raise PydanticCustomError(
                "key_with_many",
                "The field '{name}' has 'key' and 'many'. A key holds one value. Remove "
                "one of the two.",
                {"name": self.name},
            )
        return self

    @model_validator(mode="after")
    def refuse_a_user_as_key(self) -> "Field":
        if self.key and self.type == "user":
            raise PydanticCustomError(
                "key_with_user",
                "The field '{name}' has 'key' and the type 'user'. A row belongs to each "
                "person who can use the app, and no user names it. Remove 'key', and give "
                "the record a key of another type.",
                {"name": self.name},
            )
        return self

    @model_validator(mode="after")
    def refuse_a_file_as_key(self) -> "Field":
        if self.key and self.type == "file":
            raise PydanticCustomError(
                "key_with_file",
                "The field '{name}' has 'key' and the type 'file'. A key names the row in "
                "a text, and a file is no text. Remove 'key', and give the record a key of "
                "another type.",
                {"name": self.name},
            )
        return self

    @field_validator("name")
    @classmethod
    def refuse_a_name_that_druks_keeps(cls, name: str) -> str:
        # Druks shows ``key`` for a row with no title, and ``status`` is the state of the
        # work on the row.
        if name in {"id", "key", "status", "created_at", "updated_at"}:
            raise PydanticCustomError(
                "reserved_name",
                "A field cannot take the name '{name}'. Druks keeps the names id, key, "
                "status, created_at and updated_at for its own values of a record. Give "
                "the field another name.",
                {"name": name},
            )
        # A field takes its value from an input or an output of its name, and none
        # takes one of these names.
        if name in constants.FACTS | {"answers"}:
            raise PydanticCustomError(
                "reserved_name",
                "A field cannot take the name '{name}'. Druks gives each run the value "
                "workflow.{name}, so no input and no output can fill the field. Give the "
                "field another name.",
                {"name": name},
            )
        return name


class OnEvent(Part):
    """The condition of an entry of an event. With ``includeBots``, the entry also takes
    the event of a bot."""

    when: str = pydantic.Field("", min_length=1)
    include_bots: bool = False


class EventSave(OnEvent):
    """The templates that tell Druks when and how to save a row from one event.
    ``lookup`` names one field of the owner row and gives its value."""

    lookup: dict[str, str] = {}
    fields: dict[str, str] = {}

    @field_validator("lookup")
    @classmethod
    def refuse_a_lookup_without_one_key(cls, lookup: dict[str, str]) -> dict[str, str]:
        if len(lookup) != 1:
            raise PydanticCustomError(
                "lookup_without_one_key",
                "One field finds the owner row. Give exactly one entry in 'lookup'.",
            )
        return lookup


class Saves(Part):
    list_name: str = pydantic.Field("", alias="in", min_length=1)
    on_event: dict[str, EventSave]


class Column(Part):
    """One column of the list of a record. An entry of ``columns`` names a field or
    ``status``, or a path through a list to a field of the listed rows, such as
    ``copies.goes_out``. It can be a map with ``field``, ``label`` and ``description``,
    the small line under the value. The description of the title field is the small
    line of the row. A record with no title field takes it from its key."""

    field: str
    label: str = pydantic.Field("", min_length=1)
    description: str = pydantic.Field("", min_length=1)

    @model_validator(mode="before")
    @classmethod
    def take_a_name(cls, entry: object) -> object:
        if type(entry) is str:
            return {"field": entry}
        return entry


class Metric(Column):
    """One number of the app, on top of Overview and of each list page, or of a record,
    on top of the page of each row. An entry of ``metrics`` names a field of the app or
    of the record, or it is a map with ``field``, ``label`` and ``description``."""

    field: Slug


class Table(Part):
    """A table of rows of a record. ``group`` names a field that gives one group per
    choice, day or linked row. ``sort`` names the fields that order the rows of a
    group, each with ``-`` before it for the largest or newest first."""

    group: str = pydantic.Field("", min_length=1)
    sort: list[str] = []


class Calendar(Part):
    """The list of a record as a month. ``time`` names the field that gives each row
    its time: a time of the row, or a path to a time of the rows that it lists."""

    time: str = pydantic.Field(min_length=1)


class Chart(Part):
    """The list of a record as a chart, with the parameters of ``ui.Chart``. Each row
    is one point: ``categories`` names the field that gives its category, and each name
    of ``series`` a number field that gives one of its numbers."""

    kind: Literal["line", "bar", "area", "pie"]
    categories: str = pydantic.Field(min_length=1)
    series: list[str] = pydantic.Field(min_length=1)


class Timeline(Part):
    """The list of a record as one entry for each row, oldest first. ``time`` names the
    time field of the record that gives the time of a row."""

    time: str = pydantic.Field(min_length=1)


class RecordView(Part):
    """One way to show the list of a record. An entry of ``views`` has one key, the
    kind of the view."""

    table: Table | None = None
    calendar: Calendar | None = None
    chart: Chart | None = None
    timeline: Timeline | None = None

    @property
    def kind(self) -> str:
        """The key that selects this view in the address of the list."""
        return next(iter(self.model_fields_set))

    @model_validator(mode="after")
    def refuse_a_wrong_kind(self) -> "RecordView":
        if len(self.model_fields_set) != 1 or not (
            self.table or self.calendar or self.chart or self.timeline
        ):
            raise PydanticCustomError(
                "view_kinds",
                "A view needs one kind. Give 'table', 'calendar', 'chart' or 'timeline'. "
                "For a plain table, write 'table: {}'.",
            )
        return self


class AppTable(Table):
    """A table on a page of the app. ``rows`` names the record that gives its rows."""

    rows: RecordName


class AppView(Part):
    """A page of the app with its own address, column label and line under the title."""

    name: Slug
    label: str | None = None
    description: str | None = None
    table: AppTable

    def get_label(self) -> str:
        return self.label or make_label(self.name)


class Record(Part):
    name: RecordName
    label: str | None = None
    description: str | None = None
    # A template of the address of the row on another site. The page of the row links it.
    url: str = pydantic.Field("", min_length=1)
    columns: list[Column] = []
    views: list[RecordView] = []
    metrics: list[Metric] = []
    fields: Annotated[list[Field], AfterValidator(refuse_a_name_twice)]
    saves: Saves | None = None

    def get_view(self, kind: str | None) -> RecordView:
        """The view of the list that ``kind`` names. None gives the first one. A record
        without ``views`` has a table with no group and no order of its own."""
        views = self.views or [RecordView(table=Table())]
        if not kind:
            return views[0]
        [view] = [view for view in views if view.kind == kind]
        return view

    @property
    def fields_by_name(self) -> dict[str, Field]:
        return {field.name: field for field in self.fields}

    @property
    def image_field(self) -> Field | None:
        return next((field for field in self.fields if field.is_image), None)

    @property
    def title_description(self) -> str:
        """The template of the small line of a row: the ``description`` of the entry of
        ``columns`` that names the ``naming_field``."""
        for column in self.columns:
            if self.naming_field and column.field == self.naming_field.name:
                return column.description
        return ""

    @property
    def stored_fields(self) -> list[Field]:
        """The fields that the table holds: each field but the counted ones."""
        return [field for field in self.fields if not field.is_counted]

    @property
    def counted_fields(self) -> list[Field]:
        return [field for field in self.fields if field.is_counted]

    def get_label(self) -> str:
        return self.label or make_label(self.name)

    def missing_title(self) -> str:
        label = in_sentence(self.title_field.get_label())
        article = "an" if label[:1].lower() in "aeiou" else "a"
        return f"{self.get_label()} without {article} {label}"

    def get_singular(self) -> str:
        return in_sentence(self.get_label())

    def get_list_label(self) -> str:
        words = self.get_label().split()
        tail = next(
            (i for i, word in enumerate(words) if i and word.lower() in _HEAD_ENDS), len(words)
        )
        words[tail - 1] = _plural(words[tail - 1])
        if any(word.lower() in ("and", "or") for word in words[tail:]):
            words[-1] = _plural(words[-1])
        return " ".join(words)

    def get_plural(self) -> str:
        return in_sentence(self.get_list_label())

    def action_label(self, verb: str) -> str:
        label = f"{verb} {self.get_singular()}"
        return label if len(label) <= 30 else verb

    def get_count(self, count: int) -> str:
        if not count:
            return f"No {self.get_plural()}"
        return f"{count:,} {self.get_singular() if count == 1 else self.get_plural()}"

    @property
    def key_field(self) -> Field | None:
        return next((field for field in self.fields if field.key), None)

    @property
    def guest_field(self) -> Field | None:
        return next((field for field in self.fields if field.type == "guest"), None)

    @property
    def title_field(self) -> Field | None:
        return next((field for field in self.fields if field.title), None)

    @property
    def naming_field(self) -> Field | None:
        """The field that names a row: the title, or else the key."""
        return self.title_field or self.key_field

    @property
    def status_field(self) -> Field | None:
        return next((field for field in self.fields if field.is_status), None)

    def drop_hidden_fields(self, values: dict, records: dict[str, "Record"]) -> dict:
        """What ``values``, the values of a row by name, holds for a page: each value but
        those of the hidden fields, also in the rows that the row lists. ``records`` holds
        the records of the app by name."""
        shown = {}
        for name, value in values.items():
            field = self.fields_by_name.get(name)
            if field and field.is_hidden:
                continue
            if value and field and field.many and field.type in records:
                listed = records[field.type]
                value = [listed.drop_hidden_fields(row, records) for row in value]
            shown[name] = value
        return shown

    @property
    def link_column(self) -> str:
        """The column of a listed row that holds the id of the row of this record that
        lists it."""
        return f"_{snake_name(self.name)}_id"

    def find_list_of(self, listed: "Record") -> Field | None:
        """The ``many`` field of this record that lists rows of ``listed``."""
        for field in self.fields:
            if field.many and field.type == listed.name:
                return field

    def get_editable_fields(self, approval_field: Field) -> dict[str, Field]:
        """The fields that the approval covers and whose text a person can change in its
        question, by name. The box takes any text, so a field with ``choices`` is none of
        them."""
        return {
            field.name: field
            for field in self.fields
            if field.name in approval_field.covers
            and field.editable
            and field.type in ("text", "markdown")
            and not (field.many or field.choices)
        }

    def get_covered_values(self, approval_field: Field, values: dict) -> dict:
        """What ``values`` holds for each field that the approval covers. Only the id
        identifies a file."""
        covered = {}
        for field in self.fields:
            if field.name not in approval_field.covers:
                continue
            value = values[field.name]
            if field.type == "file" and value:
                value = StoredFile.model_validate(value).id
            elif field.type == "time" and value:
                # The run and the row can give the same time with different offsets.
                times = [
                    time and datetime.fromisoformat(str(time)).astimezone(UTC).isoformat()
                    for time in (value if field.many else [value])
                ]
                value = times if field.many else times[0]
            covered[field.name] = value
        return covered

    def get_approval(self, approval_field: Field, row) -> dict | None:
        """Only the person and the time of an approval that still matches the row."""
        approval = row[approval_field.name]

        if approval and approval["values"] == self.get_covered_values(approval_field, row):
            return {"by": approval["by"], "at": approval["at"]}

    @field_validator("name")
    @classmethod
    def refuse_the_name_of_a_type(cls, name: str) -> str:
        if name in constants.TYPES:
            raise PydanticCustomError(
                "reserved_name",
                "A record cannot take the name '{name}'. It is a type of a field. Give "
                "the record another name.",
                {"name": name},
            )
        if name == "User":
            raise PydanticCustomError(
                "reserved_name",
                "A record cannot take the name 'User'. Druks keeps the name for a user of "
                "Druks, the type 'user'. Give the record another name.",
            )
        return name

    @model_validator(mode="after")
    def refuse_two_keys(self) -> "Record":
        keys = [field.name for field in self.fields if field.key]
        if len(keys) > 1:
            raise PydanticCustomError(
                "two_keys",
                "The fields {names} each have 'key'. A record has at most one key. Keep "
                "one of them.",
                {"names": " and ".join(keys)},
            )
        return self

    @model_validator(mode="after")
    def refuse_two_guest_fields(self) -> "Record":
        guests = [field.name for field in self.fields if field.type == "guest"]
        if len(guests) > 1:
            raise PydanticCustomError(
                "two_guest_fields",
                "The fields {names} each have the type 'guest'. Keep one guest field.",
                {"names": " and ".join(guests)},
            )
        return self

    @model_validator(mode="after")
    def refuse_two_titles(self) -> "Record":
        titles = [field.name for field in self.fields if field.title]
        if len(titles) > 1:
            raise PydanticCustomError(
                "two_titles",
                "The fields {names} each have 'title'. Keep 'title' on one field.",
                {"names": " and ".join(titles)},
            )
        return self

    @model_validator(mode="after")
    def refuse_two_statuses(self) -> "Record":
        statuses = [field.name for field in self.fields if field.is_status]
        if len(statuses) > 1:
            raise PydanticCustomError(
                "two_statuses",
                "'{name}' already has 'status'. Keep 'status' on one field.",
                {"name": statuses[0]},
            )
        return self

    @model_validator(mode="after")
    def refuse_two_images(self) -> "Record":
        images = [field for field in self.fields if field.is_image]
        if len(images) > 1:
            raise PydanticCustomError(
                "two_images",
                "'{name}' has two pictures. Keep 'image: true' on one file field.",
                {"name": self.name},
            )
        return self

    @model_validator(mode="after")
    def refuse_two_repositories(self) -> "Record":
        repositories = [field.name for field in self.fields if field.type == "repository"]
        if len(repositories) > 1:
            raise PydanticCustomError(
                "two_repositories",
                "The fields {names} each have the type 'repository'. A record has at "
                "most one. Keep one of them.",
                {"names": " and ".join(repositories)},
            )
        return self


class Value(Entry):
    """What an input and an output share, and each field inside their ``fields``. The
    type is optional, because the format lets an input or an output with only a name
    take the type of another part. A value is required unless it is ``optional``."""

    optional: bool = False
    fields: Annotated[list["Value"], AfterValidator(refuse_a_name_twice)] = []

    @field_validator("type")
    @classmethod
    def refuse_record_only_types(cls, type_name: str | None) -> str | None:
        if type_name in ("approval", "guest"):
            raise PydanticCustomError(
                f"{type_name}_outside_record",
                "Only a field of a record can have the type '{type}'. Use another type.",
                {"type": type_name},
            )
        return type_name

    @property
    def is_required(self) -> bool:
        return not self.optional

    @property
    def is_typed(self) -> bool:
        return super().is_typed or bool(self.fields)


class Input(Value):
    name: ValueName
    default: JsonValue = None


RowValue = Annotated[dict[str, str | bool | int | float], pydantic.Field(min_length=1)]


class Output(Value):
    name: ValueName
    value: str | Annotated[list[RowValue], pydantic.Field(min_length=1)] | None = None
    # The fields that an agent writes in the rows of a ``many`` output of a record.
    writes: Annotated[list[Slug], pydantic.Field(min_length=1)] = []

    @field_validator("value", mode="wrap")
    @classmethod
    def refuse_a_wrong_value(cls, value, handler):
        try:
            return handler(value)
        except pydantic.ValidationError as error:
            raise PydanticCustomError(
                "output_value",
                "The 'value' does not fit an output. Give a text or a list of one or more "
                "maps. Give each map one or more fields. Each field holds a text, a boolean "
                "or a number.",
            ) from error

    @property
    def is_typed(self) -> bool:
        return super().is_typed or (type(self.value) is str and bool(self.value))


class StepOutput(Output):
    source: str = pydantic.Field("", alias="from", min_length=1)


def refuse_writes(outputs: list[Output]) -> list[Output]:
    for output in outputs:
        if output.writes:
            raise PydanticCustomError(
                "writes_outside_instruction",
                "The output '{name}' has 'writes'. Only an output of an instruction of an "
                "App file takes 'writes'. Remove 'writes'.",
                {"name": output.name},
            )
    return outputs


Inputs = Annotated[list[Input], AfterValidator(refuse_a_name_twice)]
Outputs = Annotated[list[Output], AfterValidator(refuse_a_name_twice)]


class Browser(Part):
    """How the browser of the agent of an instruction runs. Each key is the keyword of a
    ``BrowserSession``."""

    headless: bool = False
    read_only: bool = False


class Instruction(Part):
    """An instruction with ``skills`` and no ``prompt`` gets one fixed prompt: follow the
    skills."""

    name: Slug
    description: str | None = None
    prompt: str | None = None
    skills: list[str] = []
    outputs: Outputs = []
    browser: Browser | None = None

    @model_validator(mode="after")
    def refuse_no_prompt(self) -> "Instruction":
        if not (self.prompt or self.skills):
            raise PydanticCustomError(
                "no_prompt",
                "The instruction has neither 'prompt' nor 'skills'. Add a 'prompt', or "
                "'skills' for the agent to follow.",
            )
        return self


class Repeat(Part):
    until: str = pydantic.Field(min_length=1)
    every: float = pydantic.Field(ge=1, allow_inf_nan=False)
    times: int = pydantic.Field(ge=2)


class WorkflowStep(Part):
    # A run keeps the checkpoints ``step.<name>``, ``step.<name>.read`` and
    # ``step.<name>.write``, so a name with a dot could be the checkpoint of another step.
    name: Slug
    run: str | None = None
    shell: Shell | None = None
    instruction: str | None = None
    ask: list[str] = []
    message: str = pydantic.Field("", min_length=1)
    approves: Slug | None = None
    # The step above this one that the run goes back to when the person asks for changes.
    request_changes: Slug | None = None
    uses: str | None = None
    # One input of the Workflow file of ``uses``, and a template that gives a list. The
    # step starts the workflow of the file one time for each item.
    for_each: dict[ValueName, str] = pydantic.Field({}, min_length=1, max_length=1)
    # A call of the client of a service, ``<service>.<call>``, and its arguments by name in
    # ``with``.
    call: ServiceCall | None = None
    arguments: dict[str, JsonValue] = pydantic.Field({}, alias="with")
    once: bool = False
    fail: str = pydantic.Field("", min_length=1)
    announce: str = pydantic.Field("", min_length=1)
    remove: Slug = ""
    where: str = pydantic.Field("", min_length=1)
    # Each service whose sign-in the box or the call gets, with a dot and a name of what
    # its token can do when the service gives such names: ``gmail.read``, or ``zoom``.
    access: list[str] = []
    # The field of the record, or the input, that holds the user whose sign-in to each
    # service of ``access`` the step acts with.
    actor: str | None = None
    secrets: list[str] = []
    # The services of the agent of the workflow that the step keeps: the MCP server and
    # the sign-in of each one. An empty list keeps none. A step that reads untrusted
    # content keeps only what it needs.
    services: list[Slug] | None = None
    needs: list[str] = []
    when: str = pydantic.Field("", min_length=1)
    repeat: Repeat | None = None
    outputs: Annotated[
        list[StepOutput], AfterValidator(refuse_a_name_twice), AfterValidator(refuse_writes)
    ] = []

    def get_label(self) -> str:
        return make_label(self.name)

    @model_validator(mode="after")
    def refuse_a_wrong_mix(self) -> "WorkflowStep":
        given = {
            "run": self.run,
            "instruction": self.instruction,
            "ask": self.ask,
            "uses": self.uses,
            "call": self.call,
            "fail": self.fail,
            "remove": self.remove,
        }
        ways = [way for way, value in given.items() if value]
        if len(ways) > 1:
            raise PydanticCustomError(
                "step_ways",
                "The step has {ways}. A step has one of 'run', 'instruction', 'ask', 'uses', "
                "'call', 'fail' and 'remove'. Keep one of them.",
                {"ways": " and ".join(f"'{way}'" for way in ways)},
            )
        if self.where and not self.remove:
            raise PydanticCustomError(
                "where_without_remove",
                "The step has 'where' and no 'remove'. Name a list in 'remove' or remove 'where'.",
            )
        if self.remove and not self.where:
            raise PydanticCustomError(
                "remove_without_where",
                "The step has 'remove' and no 'where'. Give a condition in 'where'.",
            )
        if not ways and not (self.outputs and all(output.value for output in self.outputs)):
            raise PydanticCustomError(
                "step_ways",
                "The step has none of 'run', 'instruction', 'ask', 'uses', 'call', 'fail' "
                "and 'remove'. Add one of them, or give each output of the step a 'value'.",
            )
        if self.arguments and not self.call:
            raise PydanticCustomError(
                "with_without_call",
                "The step has 'with' and no 'call'. 'with' gives the arguments of a call. "
                "Add 'call', or remove 'with'.",
            )
        for output in self.outputs:
            if output.source and not self.call:
                raise PydanticCustomError(
                    "from_without_call",
                    "Only a step with 'call' can take an answer key with 'from'. "
                    "Remove 'from' from the output '{name}'.",
                    {"name": output.name},
                )
            if output.source and "value" in output.model_fields_set:
                raise PydanticCustomError(
                    "from_with_value",
                    "The output '{name}' has both 'from' and 'value'. Keep one of them.",
                    {"name": output.name},
                )
        if self.once and not self.call:
            raise PydanticCustomError(
                "once_without_call",
                "Only a step with 'call' takes 'once'. Remove 'once'.",
            )
        if self.once and self.repeat:
            raise PydanticCustomError(
                "once_with_repeat",
                "The step has 'once: true' and 'repeat'. Remove one of them.",
            )
        if "repeat" in self.model_fields_set and not self.repeat:
            raise PydanticCustomError(
                "empty_repeat",
                "The step has an empty 'repeat'. Give 'until', 'every' and 'times', "
                "or remove 'repeat'.",
            )
        if self.repeat and not (self.call or self.run):
            raise PydanticCustomError(
                "repeat_without_call_or_run",
                "Only a step with 'call' or 'run' takes 'repeat'. Remove 'repeat'.",
            )
        if self.message and not self.ask:
            raise PydanticCustomError(
                "message_without_ask",
                "The step has 'message' and no 'ask'. Move 'message' to an 'ask' step.",
            )
        if self.request_changes and not self.ask:
            raise PydanticCustomError(
                "request_changes_without_ask",
                "The step has 'requestChanges' and no 'ask'. Move 'requestChanges' to an "
                "'ask' step.",
            )
        if self.approves and not self.ask:
            raise PydanticCustomError(
                "approves_without_ask",
                "The step has 'approves' and no 'ask'. Move 'approves' to an 'ask' step.",
            )
        if self.ask and self.outputs:
            raise PydanticCustomError(
                "ask_with_outputs",
                "The step has 'ask' and 'outputs'. An 'ask' step gives only the answers "
                "of the person, as workflow.answers. Remove 'outputs', or move them to "
                "another step.",
            )
        if self.for_each and not self.uses:
            raise PydanticCustomError(
                "for_each_without_uses",
                "Only a 'uses' step on a Workflow file takes 'forEach'. Remove 'forEach'.",
            )
        if self.uses and self.outputs:
            raise PydanticCustomError(
                "uses_with_outputs",
                "The step has 'uses' and 'outputs'. A 'uses' step gives only the outputs "
                "of its Step file or its Workflow file. Remove 'outputs', or move them to "
                "another step.",
            )
        if self.fail and self.outputs:
            raise PydanticCustomError(
                "fail_with_outputs",
                "The step has 'fail' and 'outputs'. A 'fail' step ends the run. Remove 'outputs'.",
            )
        if self.fail and self.announce:
            raise PydanticCustomError(
                "fail_with_announce",
                "A 'fail' step ends the work. Remove 'announce'.",
            )
        if self.remove and self.outputs:
            raise PydanticCustomError(
                "remove_with_outputs",
                "The step has 'remove' and 'outputs'. A 'remove' step gives no value. "
                "Remove 'outputs', or move them to another step.",
            )
        if self.shell and not self.run:
            raise PydanticCustomError(
                "shell_without_run",
                "The step has 'shell' and no 'run'. Add 'run', or remove 'shell'.",
            )
        if self.secrets and not (self.run or self.instruction):
            raise PydanticCustomError(
                "secrets_without_box",
                "The step has 'secrets' and no box of its own. Only a step with 'run' or "
                "'instruction' takes 'secrets'. Remove 'secrets'.",
            )
        if self.access and not (self.run or self.instruction or self.call):
            raise PydanticCustomError(
                "access_without_box_or_call",
                "The step has 'access' and no box or call of its own. Only a step with 'run', "
                "'instruction' or 'call' takes 'access'. Remove 'access'.",
            )
        if self.actor and self.ask:
            raise PydanticCustomError(
                "actor_with_ask",
                "The step has 'actor' and 'ask'. An 'ask' step has no box, so it holds the "
                "sign-in of no user. Remove 'actor'.",
            )
        if self.actor and self.uses:
            raise PydanticCustomError(
                "actor_with_uses",
                "The step has 'actor' and 'uses'. The file that 'uses' names runs in a box "
                "of its own. Only a step with 'run', 'instruction' or 'call' acts as a user. "
                "Remove 'actor', or write the step with 'run', 'instruction' or 'call'.",
            )
        if self.actor and not self.access:
            raise PydanticCustomError(
                "actor_without_access",
                "The step has 'actor' and no 'access'. A step acts as a user with the "
                "sign-in of that user to each service of 'access'. Add 'access', or remove "
                "'actor'.",
            )
        return self


# A run keeps a checkpoint for each step by the name of the step.
Steps = Annotated[list[WorkflowStep], AfterValidator(refuse_a_name_twice)]


class EventRun(OnEvent):
    """The templates that tell Druks when and how to start a workflow from one event.
    ``subject`` gives the key of what the run is about: the key of the row of a workflow
    with a record, or else of an item of the sign-in of the event. ``actor`` gives the
    id of the person that the workflow starts as, or a list of such ids, in place of the
    sender of the event."""

    actor: str = pydantic.Field("", min_length=1)
    subject: str = pydantic.Field("", min_length=1)
    inputs: dict[str, str] = {}


class Runs(Part):
    on_record_add: bool = False
    on_record_change: list[str] = []
    on_schedule: str | None = None
    on_workflow_finished: list[str] = []
    on_event: dict[str, EventRun] = {}
    on_demand: bool = False
    skip_unchanged: bool = False


class WorkflowPart(Part):
    """What a workflow of an App file and a Workflow file share. Only the first has a
    ``record`` and a ``label``, and only the second has a ``description``. Each of the
    two refuses the keys that it does not have, so a reader finds the three on both."""

    name: str
    record: str | None = None
    label: str | None = None
    description: str | None = None
    # The saved agent that does each step that an agent answers: its slug, or the read of
    # the input or the field that holds the slug.
    agent: WorkflowAgent | None = None
    # One sandbox for the agents of the workflow and of the workflows that it calls.
    sandbox: Literal["shared"] | None = None
    runs: Runs = Runs()
    needs: list[str] = []
    inputs: Inputs = []
    outputs: Annotated[Outputs, AfterValidator(refuse_writes)] = []
    steps: Steps

    @field_validator("sandbox", mode="before")
    @classmethod
    def refuse_a_sandbox_that_is_not_shared(cls, sandbox) -> str:
        if sandbox != "shared":
            raise PydanticCustomError(
                "sandbox_not_shared",
                "'sandbox' takes only the value 'shared'. Write 'sandbox: shared', or "
                "remove 'sandbox'.",
            )
        return sandbox

    @property
    def agent_read(self) -> tuple[str, str] | None:
        """The root and the name of the value that ``agent`` reads: ``workflow`` and the
        name of an input, or ``record`` and the name of a field. None for a slug."""
        if self.agent and self.agent.startswith("{{"):
            root, _, name = self.agent[2:-2].strip().partition(".")
            return root, name

    @property
    def agent_source(self) -> str | None:
        """What gives the agent, in words, such as "input 'reviewer'". None for a slug."""
        if read := self.agent_read:
            root, name = read
            source = "input" if root == "workflow" else "field"
            return f"{source} '{name}'"

    @property
    def agent_source_label(self) -> str | None:
        """The name of a dynamic agent on the workflow page and map."""
        if read := self.agent_read:
            root, name = read
            source = "input" if root == "workflow" else "field"
            label = next(
                (entry.get_label() for entry in self.inputs if entry.name == name), make_label(name)
            )
            return f"{source} “{label}”"

    @property
    def can_request_changes(self) -> bool:
        """Whether a step has ``requestChanges``. Each step of such a workflow reads
        ``workflow.note``, what the person wants changed."""
        return any(step.request_changes for step in self.steps)

    def get_label(self) -> str:
        return self.label or make_label(self.name)

    def get_start_label(self) -> str:
        """The text of a button that only starts this workflow."""
        return self.label or (self.get_label() if len(self.get_label()) <= 30 else "Start now")

    @model_validator(mode="after")
    def refuse_a_start_that_cannot_happen(self) -> "WorkflowPart":
        if self.runs.on_record_add and not self.record:
            raise PydanticCustomError(
                "on_record_add_without_record",
                "The workflow runs 'onRecordAdd' and has no 'record'. Add 'record', "
                "or remove 'onRecordAdd'.",
            )
        if self.runs.on_record_change and not self.record:
            raise PydanticCustomError(
                "on_record_change_without_record",
                "The workflow runs 'onRecordChange' and has no 'record'. A change starts "
                "a run on a row. Add 'record', or remove 'onRecordChange'.",
            )
        return self

    @model_validator(mode="after")
    def refuse_an_actor_step_without_a_record(self) -> "WorkflowPart":
        for step in self.steps:
            # The run waits for a user who has not allowed the app on a sign-in yet.
            if step.actor and not self.record:
                raise PydanticCustomError(
                    "actor_without_record",
                    "The step '{step}' acts as a user, and the workflow has no 'record' "
                    "to show its question to that user on. Add 'record', or remove "
                    "'actor'.",
                    {"step": step.name},
                )
        return self

    def get_fingerprint(self, step_files: dict[str, "Step"]) -> str:
        """The fingerprint of the workflow together with each of ``step_files`` that it
        uses, by name."""
        used = [step_files[step.uses] for step in self.steps if step.uses in step_files]
        return get_fingerprint([self, *used])

    def list_named_files(self) -> set[str]:
        """The name of each Step file and each Workflow file that the workflow uses or runs
        after."""
        return {step.uses for step in self.steps if step.uses} | set(self.runs.on_workflow_finished)


class AppWorkflow(WorkflowPart):
    name: Slug

    @field_validator("description")
    @classmethod
    def refuse_a_description(cls, description: str | None) -> None:
        raise PydanticCustomError(
            "description_of_an_app_workflow",
            "A workflow of an App file has no 'description'. Remove 'description'.",
        )


def list_text_answers(workflow, instructions, step_files) -> list[str]:
    """The name of each answer of a step of ``workflow`` that is one text: a text output,
    or a markdown output of a step with no agent. The markdown answer of an agent is the
    document of its call. ``instructions`` and ``step_files`` hold those parts by name."""
    names = []
    for step in workflow.steps:
        instruction = instructions.get(step.instruction)
        step_file = step_files.get(step.uses)
        outputs = [
            *step.outputs,
            *(instruction.outputs if instruction else []),
            *(step_file.outputs if step_file else []),
        ]
        has_agent = instruction or (step_file and step_file.prompt)
        forms = ("text",) if has_agent else ("text", "markdown")
        names += [output.name for output in outputs if output.type in forms and not output.many]
    return names


def list_typed_values(workflow, records, instructions, step_files, workflow_files) -> list[Entry]:
    """What gives a type to an output with only a name in ``workflow``: each field of its
    record, and each typed output of the workflow, of its steps, of their instructions,
    of their Step files and of the Workflow files that they call. ``records``,
    ``instructions``, ``step_files`` and ``workflow_files`` hold those parts by name."""
    givers = [*(records[workflow.record].fields if workflow.record else []), *workflow.outputs]
    for step in workflow.steps:
        givers += step.outputs
        if step.instruction in instructions:
            givers += instructions[step.instruction].outputs
        if step.uses in step_files:
            givers += step_files[step.uses].outputs
        if step.uses in workflow_files:
            outputs = workflow_files[step.uses].list_typed_outputs(step_files, workflow_files)
            if step.for_each:
                # The step gives a list of each output, and one joined list of an
                # output that has ``many`` itself. ``maxItems`` limits the list of one
                # called workflow, so the list of the step has no limit.
                outputs = [
                    output.model_copy(update={"many": True, "max_items": None})
                    for output in outputs
                ]
            givers += outputs
    return [giver for giver in givers if giver.is_typed]


def holds_a_sign_in(record: "Record", records: dict[str, "Record"]) -> bool:
    """Whether a row of ``record`` holds a sign-in: its key is typed with a service that
    people sign in to. The check refuses each other field typed with such a service, so the
    key is the only one."""
    key = record.key_field
    return bool(
        key and key.type not in records and key.type in service_registry.list_sign_in_services()
    )


def list_user_sign_ins(workflow: "WorkflowPart") -> frozenset[str]:
    """The services whose sign-in a step of ``workflow`` takes from the user that its
    ``actor`` names: each service of the ``access`` of such a step."""
    return frozenset(
        entry.partition(".")[0] for step in workflow.steps if step.actor for entry in step.access
    )


def get_fingerprint(parts: list[Part]) -> str:
    """The fingerprint of a workflow: of ``parts``, the workflow and each Step file that
    it uses, which together decide the checkpoints of a run. It leaves out each key
    that has its default, so a new key of the format changes no fingerprint."""
    declared = "".join(part.model_dump_json(exclude_defaults=True) for part in parts)
    return hashlib.sha256(declared.encode()).hexdigest()


def find_declaration(entry: Entry, givers: list[Entry]) -> Entry | None:
    """The part that gives the type of ``entry``: the entry itself when it is typed,
    or else the first of ``givers`` with its name. An entry with only a name takes its
    type, choices, ``many`` and limits from that part. It is None when no part gives
    the type."""
    if entry.is_typed:
        return entry
    return next((giver for giver in givers if giver.name == entry.name), None)


def find_asked(
    name: str, workflow, records: dict[str, "Record"], givers: list[Entry]
) -> Entry | None:
    """The part that gives the type of the value that ``name`` of an ``ask`` names: one
    of ``givers`` or an input of ``workflow`` with that name, or else, for a name with a
    dot, the field that the name reaches through a link of the record to one row. It is
    None when no part gives the type."""
    path = name.split(".")
    if len(path) == 1:
        return next(
            (
                entry
                for entry in [*givers, *workflow.inputs]
                if entry.name == name and entry.is_typed
            ),
            None,
        )
    return find_field(records.get(workflow.record), records, path)


def find_field(
    record: "Record | None", records: dict[str, "Record"], path: list[str]
) -> "Field | None":
    """The field of ``record`` that ``path`` names, also through a link of the record to
    one row, or None."""
    field = None
    for part in path:
        field = next(
            (each for each in (record.fields if record else []) if each.name == part), None
        )
        # A ``many`` field holds rows, and a step reads no field through them.
        record = records.get(field.type) if field and not field.many else None
    return field


def get_asked_form(declaration: Entry, records: dict[str, "Record"]) -> str:
    """How an ``ask`` step shows a value of the type of ``declaration``. Each item of a
    ``many`` text is one of the ``questions``. Each other value is context: ``rows`` of a
    record or of ``fields``, a ``markdown``, a ``file`` or a ``text``. It is empty for a
    type that an ``ask`` step cannot show without an approval."""
    fields = declaration.fields
    # An entry with only ``choices`` holds text.
    holds_text = declaration.type == "text" or not (declaration.type or fields)
    if declaration.many:
        if declaration.type in records or fields:
            return "rows"
        return "questions" if holds_text else ""
    if declaration.type in ("markdown", "file"):
        return declaration.type
    return "text" if holds_text else ""


def list_declarations(
    output, instruction, workflows, records, instructions, step_files, workflow_files
) -> list[Entry]:
    """The parts that give the type of ``output`` of ``instruction``: the output itself
    when it is typed, or else the part with its name in each of ``workflows`` that has
    a step with the instruction. A contract has one type for each output, so the
    check refuses parts that differ."""
    if output.is_typed:
        return [output]
    return [
        declaration
        for workflow in workflows
        if any(step.instruction == instruction.name for step in workflow.steps)
        and (
            declaration := find_declaration(
                output,
                list_typed_values(workflow, records, instructions, step_files, workflow_files),
            )
        )
    ]


class Manifest(Part):
    api_version: Literal["druks/v1"]

    def get_fingerprint(self, step_files: dict[str, "Step"]) -> str:
        """The fingerprint that the workflow of this file keeps. ``step_files`` has no part in
        it, except for a Workflow file."""
        return get_fingerprint([self])

    def list_named_files(self) -> set[str]:
        """The name of each Step file and each Workflow file that this file names. Only an App
        file and a Workflow file name one."""
        return set()


class Channel(Part):
    instructions: str = ""
    apps: Annotated[list[str], AfterValidator(keep_each_once)] = []


class Agent(Manifest):
    """The keys of an Agent file, and the text below them as ``instructions``. As in the
    other kinds, ``name`` is the slug and ``label`` is the name that people read."""

    kind: Literal["Agent"]
    name: AgentSlug
    label: Annotated[str, pydantic.StringConstraints(strip_whitespace=True, min_length=1)]
    description: str
    skills: Annotated[list[str], AfterValidator(keep_each_once)] = []
    services: Annotated[list[str], AfterValidator(keep_each_once)] = []
    parent: AgentSlug | None = None
    channels: dict[Literal["phone", "whatsapp", "slack"], Channel] = {}
    instructions: str

    @field_validator("channels")
    @classmethod
    def refuse_apps_on_slack(cls, channels: dict[str, Channel]) -> dict[str, Channel]:
        if "slack" in channels and channels["slack"].apps:
            raise PydanticCustomError("slack_apps", "Slack answers the team. Remove apps.")
        return channels

    @field_validator("parent")
    @classmethod
    def refuse_itself_as_parent(cls, parent: str | None, info: ValidationInfo) -> str | None:
        if parent and parent == info.data.get("name"):
            raise PydanticCustomError(
                "own_parent",
                "An agent cannot be its own parent. Give another slug, or remove parent.",
            )
        return parent

    def get_text(self) -> str:
        """The text of an Agent file that declares this agent."""
        fields = self.model_dump(by_alias=True, exclude_defaults=True, exclude={"instructions"})
        frontmatter = yaml.safe_dump(fields, sort_keys=False, allow_unicode=True)
        return f"---\n{frontmatter}---\n\n{self.instructions}\n"


class App(Manifest):
    kind: Literal["App"]
    name: Slug
    version: str | None = None
    icon: str | None = None
    description: str | None = None
    records: list[Record] = []
    fields: Annotated[list[Field], AfterValidator(refuse_a_name_twice)] = []
    metrics: list[Metric] = []
    views: Annotated[list[AppView], AfterValidator(refuse_a_name_twice)] = []
    navigation: list[str] = []
    # The id of an instruction and the kind of a workflow hold the name.
    instructions: Annotated[list[Instruction], AfterValidator(refuse_a_name_twice)] = []
    workflows: Annotated[list[AppWorkflow], AfterValidator(refuse_a_name_twice)] = []
    python: PackageName | None = None

    def list_named_files(self) -> set[str]:
        return {name for workflow in self.workflows for name in workflow.list_named_files()}

    @property
    def subjects(self) -> set[str]:
        return {workflow.record for workflow in self.workflows if workflow.record}

    def list_listed_subjects(self, record: Record) -> list[str]:
        """The records that a row of ``record`` lists and that a workflow works on, in
        the order of their tabs. A row of ``record`` names the first of its listed rows
        that waits for the caller or failed."""
        subjects = self.subjects
        return [field.type for field in record.fields if field.many and field.type in subjects]

    def has_activity(self, record: Record) -> bool:
        """Whether the page of a row of ``record`` has the Activity tab: a workflow of the
        record asks a person or announces a fact."""
        return any(
            step.ask or step.announce
            for workflow in self.workflows
            if workflow.record == record.name
            for step in workflow.steps
        )

    @property
    def records_with_pages(self) -> set[str]:
        return self.subjects | {
            record.name for record in self.records if any(field.editable for field in record.fields)
        }

    @property
    def records_counted_by_days(self) -> set[str]:
        """The records that a counted field with ``days`` ends at. Such a field reads
        when Druks added each row."""
        records = {record.name: record for record in self.records}
        holders = [(None, self.fields), *((record, record.fields) for record in self.records)]
        ends = set()
        for holder, fields in holders:
            for field in fields:
                if field.is_counted and field.days:
                    visited, _ = field.find_count_path(holder, records)
                    ends.add(visited[-1].name)
        return ends

    @property
    def navigable_names(self) -> set[str]:
        """The names that the column can take. Only a record with row pages has a list."""
        pages = self.records_with_pages
        return {record.name for record in self.records if record.name in pages} | {
            view.name for view in self.views
        }

    @property
    def navigation_names(self) -> list[str]:
        """The records and views in column order. By default, list top-level records."""
        if self.navigation:
            return self.navigation
        pages = self.records_with_pages
        listed = {field.type for record in self.records for field in record.fields if field.many}
        return [
            record.name
            for record in self.records
            if record.name in pages and record.name not in listed
        ]

    @property
    def navigation_record_names(self) -> list[str]:
        """The records with a list page, in column order. A view has no list count."""
        pages = self.records_with_pages
        return [name for name in self.navigation_names if name in pages]

    @property
    def overview_workflows(self) -> list[AppWorkflow]:
        """The workflows that a person starts without a row."""
        return [
            workflow
            for workflow in self.workflows
            if not workflow.record and workflow.runs.on_demand
        ]

    def list_start_workflows(self, record: Record) -> list[AppWorkflow]:
        """The workflows that a person starts on a row of ``record``."""
        return [
            workflow
            for workflow in self.workflows
            if workflow.record == record.name and workflow.runs.on_demand
        ]

    @property
    def has_overview(self) -> bool:
        """Whether the app opens on Overview before its lists and views."""
        return len(self.navigation_names) > 1 or bool(self.overview_workflows)


class Workflow(WorkflowPart, Manifest):
    """A Workflow file keeps nothing between two starts, so it has no record. It refuses
    each key that needs one where the file gives it, before the rules of ``WorkflowPart``
    run, so that the refusal says what a Workflow file can do about it."""

    kind: Literal["Workflow"]
    name: PoolName
    instructions: Annotated[list[Instruction], AfterValidator(refuse_a_name_twice)] = []

    @field_validator("record", "label")
    @classmethod
    def refuse_a_key_of_an_app_workflow(cls, value: str | None, info: ValidationInfo) -> None:
        raise PydanticCustomError(
            "key_of_an_app_workflow",
            "A Workflow file has no '{key}'. Only a workflow of an App file has one. Remove "
            "'{key}'.",
            {"key": info.field_name},
        )

    @field_validator("runs")
    @classmethod
    def refuse_a_start_of_an_app_workflow(cls, runs: Runs) -> Runs:
        if runs.on_record_add:
            raise PydanticCustomError(
                "on_record_add_without_record",
                "The workflow runs 'onRecordAdd', and a Workflow file has no record. "
                "Remove 'onRecordAdd'. Give the App file that owns the record a workflow "
                "on the record that runs 'onRecordAdd' and names this file in a 'uses' "
                "step.",
            )
        if runs.on_record_change:
            raise PydanticCustomError(
                "on_record_change_without_record",
                "The workflow runs 'onRecordChange', and a Workflow file has no record. "
                "Remove 'onRecordChange'. Give the App file that owns the record a "
                "workflow on the record that runs 'onRecordChange' and names this file in "
                "a 'uses' step.",
            )
        return runs

    @field_validator("steps")
    @classmethod
    def refuse_an_actor_step(cls, steps: list[WorkflowStep]) -> list[WorkflowStep]:
        for step in steps:
            if step.actor:
                raise PydanticCustomError(
                    "actor_without_app",
                    "The step '{step}' acts as a user, and a Workflow file has no record to "
                    "show its question to that user on. Remove 'actor'. Give an App file a "
                    "workflow on a record with this step.",
                    {"step": step.name},
                )
        return steps

    def list_typed_outputs(
        self, step_files: dict[str, "Step"], workflow_files: dict[str, "Workflow"]
    ) -> list[Entry]:
        """Each output as the part that gives its type, or the output itself when no part
        does."""
        givers = list_typed_values(
            self,
            records={},
            instructions={instruction.name: instruction for instruction in self.instructions},
            step_files=step_files,
            # A file that calls itself through other files would be read with no end.
            # Each file is read once on the way down.
            workflow_files={
                name: other for name, other in workflow_files.items() if name != self.name
            },
        )
        return [find_declaration(output, givers) or output for output in self.outputs]


class Step(Manifest):
    kind: Literal["Step"]
    name: PoolName
    description: str | None = None
    inputs: Inputs = []
    outputs: Annotated[Outputs, AfterValidator(refuse_writes)] = []
    # Each service whose sign-in the box gets, with a dot and a name of what its token
    # can do when the service gives such names: ``gmail.read``, or ``zoom``.
    access: list[str] = []
    secrets: list[str] = []
    run: str | None = None
    shell: Shell | None = None
    prompt: str | None = None
    skills: list[str] = []
    browser: Browser | None = None

    @model_validator(mode="after")
    def refuse_a_wrong_mix(self) -> "Step":
        if bool(self.run) == bool(self.prompt):
            raise PydanticCustomError(
                "step_ways",
                "A Step file has one of 'run' and 'prompt'. Keep exactly one of them.",
            )
        if self.browser and self.run:
            raise PydanticCustomError(
                "browser_without_prompt",
                "The step has 'browser' and 'run'. Only the agent of a 'prompt' drives a "
                "browser. Use 'prompt', or remove 'browser'.",
            )
        if self.shell and not self.run:
            raise PydanticCustomError(
                "shell_without_run",
                "The step has 'shell' and no 'run'. Add 'run', or remove 'shell'.",
            )
        return self


def refuse_an_attribute_of_a_model(name: str) -> str:
    # A field named like an attribute of a model hides that attribute.
    if name.startswith("model_") or hasattr(BaseModel, name):
        raise PydanticCustomError(
            "model_field_name",
            "A pydantic model cannot take '{name}' as a field. Give it another name.",
            {"name": name},
        )
    return name


class CardField(Part):
    name: Slug
    label: str | None = None
    help: str | None = None

    @field_validator("name")
    @classmethod
    def refuse_a_name_of_a_model(cls, name: str) -> str:
        # Each secret and each fact is one field of the Settings model of the service.
        return refuse_an_attribute_of_a_model(name)


class CardSecret(CardField):
    """A secret of the card. ``header`` names the HTTP header that carries the secret
    alone, from the client of the service and from the secrets proxy of a box. A fact is
    no credential, so it has no header."""

    header: HeaderName | None = None


class Service(Manifest):
    kind: Literal["Service"]
    name: Slug
    description: str | None = None
    # The secrets proxy puts a secret only in a request to this host.
    host: Annotated[
        str,
        named(
            constants.HOST,
            "is not a host. Give the name of the host with no scheme, no port and no "
            "path, such as api.mailgun.net.",
        ),
    ]
    secrets: Annotated[list[CardSecret], AfterValidator(refuse_a_name_twice)]
    # The fields of the card that are not secrets, such as the id of an account.
    facts: Annotated[list[CardField], AfterValidator(refuse_a_name_twice)] = []

    @field_validator("secrets")
    @classmethod
    def refuse_no_secret(cls, secrets: list[CardSecret]) -> list[CardSecret]:
        if secrets:
            return secrets
        raise PydanticCustomError(
            "no_secret",
            "A Service file has no secret, so its card has nothing to paste. Add a secret.",
        )

    @field_validator("secrets")
    @classmethod
    def refuse_a_header_twice(cls, secrets: list[CardSecret]) -> list[CardSecret]:
        # HTTP reads the name of a header in any case, so X-Api-Key and x-api-key are one header.
        headers = [secret.header.lower() for secret in secrets if secret.header]
        for secret in secrets:
            if secret.header and headers.count(secret.header.lower()) > 1:
                raise PydanticCustomError(
                    "header_twice",
                    "Two secrets name the header '{header}'. A header carries one secret, and "
                    "the case of its letters does not count. Give one of the two another "
                    "header.",
                    {"header": secret.header},
                )
        return secrets

    @model_validator(mode="after")
    def refuse_a_name_in_both_lists(self) -> "Service":
        refuse_a_name_twice([*self.secrets, *self.facts])
        return self


class WatcherRuns(Part):
    on_schedule: str


class EventField(Part):
    """A field of the event of a watcher. The type is the type of the input that a
    workflow reads the field with. A file can give only the name, and the field is then a
    text."""

    name: Slug
    type: Literal["markdown", "text", "number", "boolean", "time"] = "markdown"
    many: bool = False

    @model_validator(mode="before")
    @classmethod
    def take_a_name(cls, field: object) -> object:
        # ast-grep-ignore: rule-3 -- A file gives a field as a name or as an object.
        return {"name": field} if isinstance(field, str) else field

    @field_validator("name")
    @classmethod
    def refuse_a_word_of_the_event(cls, name: str) -> str:
        # The event of a sign-in names the sign-in in ``sign_in``, at the top of the event.
        if name == "sign_in":
            raise PydanticCustomError(
                "reserved_name",
                "A field of an event cannot take the name 'sign_in'. Druks gives the event "
                "of a sign-in that name. Give the field another name.",
            )
        # Each field of the event is one field of its model.
        return refuse_an_attribute_of_a_model(name)


class Emits(Part):
    """The event of a watcher. ``key`` names the field that identifies the item of one
    event, such as an email, and ``title`` names the field that shows the item to a person.
    A run that the event starts on a sign-in is about that item."""

    name: str
    label: str | None = None
    key: Slug | None = None
    title: Slug | None = None
    fields: list[EventField] = []

    @property
    def field_names(self) -> list[str]:
        return [field.name for field in self.fields]

    @model_validator(mode="after")
    def refuse_a_name_of_no_field(self) -> "Emits":
        for word, name in (("key", self.key), ("title", self.title)):
            if name and name not in self.field_names:
                raise PydanticCustomError(
                    "name_of_no_field",
                    "'{word}' names '{name}', which is no field of the event. Name a field "
                    "of 'fields'.",
                    {"word": word, "name": name},
                )
        return self


class Watcher(Manifest):
    """A Watcher file polls with the client of the watched service: with a call of the
    client in ``call``, or with the function ``poll`` that the Python of ``run`` defines.
    ``with`` gives the other arguments of either by name."""

    kind: Literal["Watcher"]
    name: PoolName
    description: str | None = None
    watches: str
    # What the watcher needs of the polled sign-in, written as the ``access`` of a step.
    # The token of the client is the token of the whole sign-in.
    access: list[str] = []
    runs: WatcherRuns
    emits: Emits
    run: str | None = None
    call: ServiceCall | None = None
    arguments: dict[str, JsonValue] = pydantic.Field({}, alias="with")

    @model_validator(mode="after")
    def refuse_a_wrong_mix(self) -> "Watcher":
        if bool(self.run) == bool(self.call):
            raise PydanticCustomError(
                "watcher_ways",
                "A Watcher file has one of 'run' and 'call'. Keep exactly one of them.",
            )
        if self.call:
            service = self.call.partition(".")[0]
            if service != self.watches:
                raise PydanticCustomError(
                    "call_of_another_service",
                    "'call' names a call of '{service}', and the file watches '{watches}'. "
                    "Druks calls the client of the watched service. Name a call of '{watches}'.",
                    {"service": service, "watches": self.watches},
                )
        return self


MANIFEST = TypeAdapter(Annotated[App | Workflow | Step | Service | Watcher, Discriminator("kind")])
