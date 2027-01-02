"""A model here decides only what one file can decide by itself."""

import hashlib
import math
from collections.abc import Container, Iterable, Iterator
from typing import TYPE_CHECKING, Annotated, Literal

import jinja2
import pydantic
import yaml
from croniter import croniter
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

from druks.core.utils.numbers import format_number
from druks.mcp.constants import HEADER_NAME_PATTERN
from druks.models import snake_name
from druks.registry import is_sealed, service_registry

from . import constants, field_types
from .contracts import named
from .exceptions import ManifestError

if TYPE_CHECKING:
    from druks import services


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
    # The comparison is false for NaN too. ``math.isfinite`` raises ``OverflowError`` for a
    # whole number that no float holds.
    if not -math.inf < limit < math.inf:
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


def choice_label(choice: str) -> str:
    # No ``snake_name`` here: a choice keeps the capitals that the author wrote.
    words = choice.replace("_", " ").replace("-", " ")
    return words[:1].upper() + words[1:]


def make_label(name: str) -> str:
    return choice_label(snake_name(name))


def join_labels(labels: list[str]) -> str:
    # Quotes keep a long label apart from the words of the sentence around it.
    words = [f"“{label}”" if len(label.split()) >= 3 else label for label in labels]
    if len(words) > 3:
        words = [*words[:2], f"{len(words) - 2} more"]
    if len(words) == 1:
        return words[0]
    return f"{', '.join(words[:-1])} and {words[-1]}"


def is_cron(text: str) -> bool:
    # DBOS reads a sixth field as seconds at the start, croniter as seconds at the end.
    return len(text.split()) == 5 and croniter.is_valid(text)


TypeName = Annotated[
    str,
    named(
        constants.RECORD_NAME,
        f"is not a type. Use {', '.join(field_types.FieldType.by_key)}, or the name of a record "
        "or a service.",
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
    """The root and the field names of a read such as ``record.repo.name``. A template must
    print that read and nothing else. Anything else gives ``("", [])``."""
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


def get_field_reads(template: nodes.Template, root: str) -> set[str]:
    fields = set()
    for read in template.find_all((nodes.Getattr, nodes.Getitem)):
        name, path = split_read(read)
        if name == root and len(path) == 1:
            fields.add(path[0])
    return fields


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
# A step has at most one of these keys. A step with none only fills the ``value`` of its outputs.
STEP_KEYS = ("run", "instruction", "ask", "uses", "call", "fail", "remove")


class Part(BaseModel):
    # Strict, so that a part converts no value: ``key: "yes"`` is no true or false.
    model_config = ConfigDict(extra="forbid", alias_generator=to_camel, strict=True)


class Entry(Part):
    """A field, an input or an output."""

    name: Slug
    # An input or an output with only a name takes the type of another part.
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
        return bool(self.type or self.choices)

    @property
    def uses_choice_label(self) -> bool:
        return bool(self.choices)

    @property
    def held_type(self) -> str:
        return self.type or "text"

    def holds_one(self, type_name: str) -> bool:
        return not self.many and self.held_type == type_name

    def lists_rows(self, records: Container[str]) -> bool:
        return self.many and self.type in records

    def links_to_row(self, records: Container[str]) -> bool:
        return not self.many and self.type in records

    def has_endless_rows(self, records: dict[str, "Record"], above: tuple[str, ...] = ()) -> bool:
        """Whether the rows of the entry list each other in a circle, so that its value has
        no type."""
        fields = self.fields
        if self.lists_rows(records):
            if self.type in above:
                return True
            fields, above = records[self.type].stored_fields, (*above, self.type)
        return any(field.has_endless_rows(records, above) for field in fields)

    def get_type(
        self, records: "dict[str, Record] | None" = None, accounts: Container[str] = ()
    ) -> field_types.FieldType:
        """Ask again at each use: the services that can type an entry change while Druks runs.
        Without ``records``, a name that Druks does not know counts as the name of a record,
        so the answer holds only for what needs no record."""
        if not self.type:
            type_class = field_types.UntypedType
        elif self.type in field_types.FieldType.by_key:
            type_class = field_types.FieldType.by_key[self.type]
        # A run keeps the names of these accounts, also when Druks no longer has the service.
        elif self.type in accounts:
            type_class = field_types.AccountType
        # ``web`` has no service. It reads only files that the worker checked, and no check of
        # this module tells the type of a service from the name of a record.
        elif not is_sealed() and self.find_sign_in_service():
            type_class = field_types.SignInType
        elif not is_sealed() and self.find_account_service():
            type_class = field_types.AccountType
        # A name that is no record is a service that Druks lost after it loaded the file, and
        # the value is then read as the row holds it.
        # A Workflow file has no records, and its empty dict is not the same as no dict.
        # ast-grep-ignore: rule-2
        elif records is not None and self.type not in records:
            type_class = field_types.FieldType
        elif self.many:
            type_class = field_types.RowsType
        else:
            type_class = field_types.LinkType
        return type_class(self, records)

    def list_items(self, value) -> list:
        return value if self.many else [value]

    def list_row_columns(self, records: "dict[str, Record]") -> "list[Entry]":
        """The fields of each row of the value that a person gives."""
        if self.lists_rows(records):
            stored = records[self.type].stored_fields
            return [field for field in stored if field.get_type(records).is_given]
        return self.fields

    def list_limits(self) -> list[str]:
        limits = []
        # ast-grep-ignore: rule-2 -- Either end of a range can be zero.
        if self.minimum is not None and self.maximum is not None:
            limits.append(f"From {self.minimum:g} to {self.maximum:g}.")
        elif self.minimum:
            limits.append(f"At least {self.minimum:g}.")
        # ast-grep-ignore: rule-2 -- A maximum of zero rules out positive numbers.
        elif self.maximum is not None:
            limits.append(f"At most {self.maximum:g}.")
        if self.max_length:
            limits.append(f"Up to {self.max_length:,} characters.")
        # ast-grep-ignore: rule-2 -- A limit of zero allows only an empty list.
        if self.max_items is not None:
            limits.append(f"At most {self.max_items}.")
        return limits

    def takes_named_value(self, published: Container[str]) -> bool:
        return self.get_type().is_filled_by_name and self.name in published

    @property
    def takes_typed_value(self) -> bool:
        """Whether a template gives the entry a number, a list or another value that is no
        text."""
        return bool(self.many or self.fields or self.get_type().is_typed_by_template)

    def find_sign_in_service(self) -> "type[services.Service] | None":
        service = service_registry.get_declared(self.type)
        if service and service.Authentication.has_sign_in():
            return service

    def find_account_service(self) -> "type[services.Service] | None":
        service = service_registry.get_declared(self.type)
        if service and service.has_granted_accounts():
            return service

    def find_declaration(self, givers: "Iterable[Entry]") -> "Entry | None":
        """An entry with only a name takes its type, ``choices``, ``many`` and limits from
        the first of ``givers`` with that name. None when no part gives the type."""
        if self.is_typed:
            return self
        return next((giver for giver in givers if giver.name == self.name), None)

    def get_asked_form(self, records: "dict[str, Record]") -> str:
        """``questions``, ``rows``, ``markdown``, ``file`` or ``text``. Empty for a type that
        an ``ask`` step cannot show without an approval."""
        has_columns = self.fields or self.type in records
        if self.many and has_columns:
            return "rows"
        return self.get_type(records).get_asked_form()

    def get_label(self) -> str:
        return self.label or make_label(self.name)

    @model_validator(mode="after")
    def refuse_choices_of_a_type_with_no_text(self) -> "Entry":
        if self.choices and not self.get_type().holds_text:
            raise PydanticCustomError(
                "choices_with_no_text",
                "'{name}' has 'choices' and the type '{type}'. Each choice is a text, and "
                "a value of that type is none. Remove 'choices', or remove 'type'.",
                {"name": self.name, "type": self.type},
            )
        return self

    @model_validator(mode="after")
    def refuse_many_of_a_single_type(self) -> "Entry":
        held = self.get_type().single
        if self.many and held:
            raise PydanticCustomError(
                "many_of_a_single_type",
                "'{name}' has the type '{type}' and 'many'. A value of the type '{type}' "
                "holds {held}. Remove 'many'.",
                {"name": self.name, "type": self.type, "held": held},
            )
        return self

    @model_validator(mode="after")
    def refuse_a_limit_that_nothing_reads(self) -> "Entry":
        field_type = self.get_type()
        holds_text = bool(self.type) and field_type.holds_text
        limits = [
            ("minimum", self.minimum, field_type.has_range, "a value of the type 'number'"),
            ("maximum", self.maximum, field_type.has_range, "a value of the type 'number'"),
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
    key: bool = False
    title: bool = False
    # The word that a row shows as its state while no workflow gives it one.
    is_status: bool = pydantic.Field(False, alias="status")
    # The picture that a list shows before the title of the row.
    is_image: bool = pydantic.Field(False, alias="image")
    # A field for the steps: a page shows it only where the file names it, such as in ``columns``.
    is_hidden: bool = pydantic.Field(False, alias="hidden")
    editable: bool = False
    covers: list[Slug] = pydantic.Field([], alias="of")
    # The fields of the record that can fill each input of the drawing of an account, as
    # ``Service.preview_inputs`` lists the inputs. The first one with a value fills it.
    preview: dict[Slug, Annotated[list[Slug], pydantic.Field(min_length=1)]] = {}
    # A counted field is a number that Druks counts when it reads, and that no table holds.
    # ``days`` keeps only the rows that Druks added in that many last days.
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
        [key] = self.count_keys
        return key

    @property
    def is_counted(self) -> bool:
        return bool(self.count_keys)

    @property
    def holds_one_plain_value(self) -> bool:
        """One text, number, true or false, or time."""
        return not self.many and self.get_type().is_plain

    @property
    def path(self) -> str:
        return self.count or self.sum or self.max or self.median

    @property
    def is_rewritable(self) -> bool:
        """Whether a person can write over the value in a question."""
        if not self.editable or self.many:
            return False
        # The box of a question takes any text, so it cannot hold a field to its choices.
        return not self.choices and self.get_type().is_prose

    def find_count_path(
        self, holder: "Record | None", records: dict[str, "Record"]
    ) -> tuple[list["Record"], "Field | None"]:
        """The records that the path visits, without ``holder``, and the field that it ends
        at, if it names one. ``holder`` is None for a field of the app. Raise
        ``ManifestError`` for a path that does not give one number or one value per row."""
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

            if field and field.lists_rows(records):
                record = records[field.type]
                visited.append(record)
            elif field and visited and index == len(names) - 1:
                last_field = field
            else:
                raise ManifestError(
                    f"'{name}' in '{self.path}' names no list of '{record.name}'. "
                    "Follow a 'many' field that lists a record, or end at a field of that record."
                )
        ends_at_number = last_field and last_field.holds_one("number")
        if not (self.count or ends_at_number):
            raise ManifestError(
                f"'{self.path}' gives no single number per row. End at a field of type 'number'."
            )
        ends_at_list = last_field and last_field.many
        if self.count and ends_at_list:
            raise ManifestError(
                f"'{self.path}' gives no single value per row. End at a field that holds one value."
            )
        return visited, last_field

    def get_where_value(self, name: str, holder: "Record | None") -> "JsonValue | Field":
        """The value as the file gives it, or the field of ``holder`` that
        ``{{ record.<field> }}`` reads. Raise ``ManifestError`` for another text with
        ``{{``."""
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
        # Only an input or an output takes ``fields``.
        return []

    def takes_event_value(self, records: dict[str, "Record"]) -> bool:
        if self.is_counted:
            return False
        return self.get_type(records).takes_events and not self.lists_rows(records)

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
    def refuse_a_wrong_key(self) -> "Field":
        if self.key and self.many:
            raise PydanticCustomError(
                "key_with_many",
                "The field '{name}' has 'key' and 'many'. A key holds one value. Remove "
                "one of the two.",
                {"name": self.name},
            )
        reason = self.get_type().no_key_reason
        if self.key and reason:
            raise PydanticCustomError(
                f"key_with_{self.type}",
                "The field '{name}' has 'key' and the type '{type}'. {reason} Remove 'key', "
                "and give the record a key of another type.",
                {"name": self.name, "type": self.type, "reason": reason},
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
    when: str = pydantic.Field("", min_length=1)
    # Without it, the entry takes no event of a bot.
    include_bots: bool = False


class EventSave(OnEvent):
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
    # A field, ``status``, or a path through a list to a field of the listed rows, such as
    # ``copies.goes_out``.
    field: str
    label: str = pydantic.Field("", min_length=1)
    # The small line under the value. On the title field, or on the key of a record with no
    # title, it is the small line of the row.
    description: str = pydantic.Field("", min_length=1)

    @model_validator(mode="before")
    @classmethod
    def take_a_name(cls, entry: object) -> object:
        if type(entry) is str:
            return {"field": entry}
        return entry


class Metric(Column):
    field: Slug


class Table(Part):
    # A field that gives one group for each choice, day or linked row.
    group: str = pydantic.Field("", min_length=1)
    # The fields that order the rows of a group. ``-`` before a name puts the largest or the
    # newest first.
    sort: list[str] = []


class Calendar(Part):
    # A time of the row, or a path to a time of the rows that it lists.
    time: str = pydantic.Field(min_length=1)


class Chart(Part):
    kind: Literal["line", "bar", "area", "pie"]
    # The rows with the same value of this field make one point.
    categories: str = pydantic.Field(min_length=1)
    series: list[str] = pydantic.Field(min_length=1)


class Timeline(Part):
    time: str = pydantic.Field(min_length=1)


class RecordView(Part):
    table: Table | None = None
    calendar: Calendar | None = None
    chart: Chart | None = None
    timeline: Timeline | None = None

    @property
    def kind(self) -> str:
        # ``refuse_a_wrong_kind`` leaves exactly one key set.
        return next(iter(self.model_fields_set))

    @model_validator(mode="after")
    def refuse_a_wrong_kind(self) -> "RecordView":
        if len(self.model_fields_set) != 1 or not getattr(self, self.kind):
            raise PydanticCustomError(
                "view_kinds",
                "A view needs one kind. Give 'table', 'calendar', 'chart' or 'timeline'. "
                "For a plain table, write 'table: {}'.",
            )
        return self


class AppTable(Table):
    rows: RecordName


class AppView(Part):
    name: Slug
    label: str | None = None
    description: str | None = None
    table: AppTable

    def get_label(self) -> str:
        return self.label or make_label(self.name)


class Record(Part):
    name: RecordName
    label: str | None = None
    label_plural: str | None = None
    description: str | None = None
    # A template of the address of the row on another site. The page of the row links it.
    url: str = pydantic.Field("", min_length=1)
    columns: list[Column] = []
    views: list[RecordView] = []
    metrics: list[Metric] = []
    fields: Annotated[list[Field], AfterValidator(refuse_a_name_twice)]
    saves: Saves | None = None

    def get_view(self, kind: str | None) -> RecordView:
        """None gives the first view. ``kind`` is otherwise one of ``view_names``."""
        views = self.views or [RecordView(table=Table())]
        if not kind:
            return views[0]
        [view] = [view for view in views if view.kind == kind]
        return view

    @property
    def view_names(self) -> tuple[str, ...]:
        return tuple(view.kind for view in self.views) or ("table",)

    @property
    def fields_by_name(self) -> dict[str, Field]:
        return {field.name: field for field in self.fields}

    def find_field(self, path: list[str], records: dict[str, "Record"]) -> Field | None:
        """None when a part of ``path`` names no field, and after a ``many`` field: a step
        reads no field through a list."""
        field = None
        record = self
        for name in path:
            field = record.fields_by_name.get(name) if record else None
            record = records.get(field.type) if field and not field.many else None
        return field

    def has_path(self, path: list[str], records: dict[str, "Record"]) -> bool:
        """Whether a template can read ``path`` of a row. Unlike ``find_field``, it goes
        through a ``many`` field."""
        record = self
        for name in path:
            # The field above holds no row, and a file cannot tell what its value holds.
            if not record:
                return True
            fields = record.fields_by_name
            if name not in fields:
                return False
            record = records.get(fields[name].type)
        return True

    def find_listed_field(
        self, path: str, records: dict[str, "Record"]
    ) -> tuple[Field | None, Field | None]:
        """The list field and the field of its rows that ``<list>.<field>`` names. Both are
        None when ``path`` goes through no list. The second is None when the rows have no
        such field."""
        list_name, dot, name = path.partition(".")
        holder = self.fields_by_name.get(list_name)
        if dot and holder and holder.lists_rows(records):
            return holder, records[holder.type].fields_by_name.get(name)
        return None, None

    def list_link_fields(self, records: Container[str]) -> list[Field]:
        return [field for field in self.fields if field.links_to_row(records)]

    def list_column_fields(self, records: Container[str]) -> list[Field]:
        # A list field has no column: each listed row names the row that lists it.
        return [field for field in self.stored_fields if not field.lists_rows(records)]

    def holds_a_sign_in(self, records: Container[str]) -> bool:
        # The check refuses each other field of such a type, so only the key can hold one.
        key = self.key_field
        return bool(key and key.type not in records and key.find_sign_in_service())

    def list_fields_of(self, type_name: str) -> list[Field]:
        return [field for field in self.fields if field.type == type_name]

    @property
    def image_field(self) -> Field | None:
        return next((field for field in self.fields if field.is_image), None)

    @property
    def title_description(self) -> str:
        """The template of the small line of a row."""
        for column in self.columns:
            if self.naming_field and column.field == self.naming_field.name:
                return column.description
        return ""

    @property
    def stored_fields(self) -> list[Field]:
        return [field for field in self.fields if not field.is_counted]

    @property
    def counted_fields(self) -> list[Field]:
        return [field for field in self.fields if field.is_counted]

    def get_label(self) -> str:
        return self.label or make_label(self.name)

    def get_label_plural(self) -> str:
        return self.label_plural or f"{self.get_label()}s"

    def action_label(self, verb: str) -> str:
        label = f"{verb} {self.get_label()}"
        return label if len(label) <= 30 else verb

    def get_count(self, count: int) -> str:
        if not count:
            return f"No {self.get_label_plural()}"
        if count == 1:
            return f"1 {self.get_label()}"
        return f"{format_number(count)} {self.get_label_plural()}"

    @property
    def key_field(self) -> Field | None:
        return next((field for field in self.fields if field.key), None)

    @property
    def guest_field(self) -> Field | None:
        return next(iter(self.list_fields_of("guest")), None)

    @property
    def title_field(self) -> Field | None:
        return next((field for field in self.fields if field.title), None)

    @property
    def naming_field(self) -> Field | None:
        return self.title_field or self.key_field

    @property
    def status_field(self) -> Field | None:
        return next((field for field in self.fields if field.is_status), None)

    def get_operation(self, action: str) -> str:
        return f"{action}_{snake_name(self.name)}"

    def list_edit_fields(self, records: Container[str]) -> list[Field]:
        # The listed rows are rows of their own, so an edit of this row does not write them.
        return [field for field in self.fields if field.editable and not field.lists_rows(records)]

    def drop_hidden_fields(self, values: dict, records: dict[str, "Record"]) -> dict:
        shown = {}
        for name, value in values.items():
            field = self.fields_by_name.get(name)
            if field and field.is_hidden:
                continue
            if value and field and field.lists_rows(records):
                listed = records[field.type]
                value = [listed.drop_hidden_fields(row, records) for row in value]
            shown[name] = value
        return shown

    @property
    def link_column(self) -> str:
        """The column of a listed row, not of this record, that names the row that lists
        it."""
        return f"_{snake_name(self.name)}_id"

    def find_list_of(self, listed: "Record") -> Field | None:
        for field in self.fields:
            if field.lists_rows([listed.name]):
                return field

    def get_editable_fields(self, approval_field: Field) -> dict[str, Field]:
        return {
            field.name: field
            for field in self.fields
            if field.name in approval_field.covers and field.is_rewritable
        }

    def get_covered_values(self, approval_field: Field, values: dict) -> dict:
        return {
            field.name: field.get_type().get_covered_value(values[field.name])
            for field in self.fields
            if field.name in approval_field.covers
        }

    def get_approval(self, approval_field: Field, row) -> dict | None:
        """The person and the time. None when the row has no approval, or a covered value
        changed since."""
        approval = row[approval_field.name]

        if approval and approval["values"] == self.get_covered_values(approval_field, row):
            return {"by": approval["by"], "at": approval["at"]}

    @field_validator("name")
    @classmethod
    def refuse_the_name_of_a_type(cls, name: str) -> str:
        if name in field_types.FieldType.by_key:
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
    def refuse_two_of_one_kind(self) -> "Record":
        fields = self.fields
        rules = [
            (
                "two_keys",
                [field.name for field in fields if field.key],
                "The fields {names} each have 'key'. A record has at most one key. Keep "
                "one of them.",
            ),
            (
                "two_guest_fields",
                [field.name for field in self.list_fields_of("guest")],
                "The fields {names} each have the type 'guest'. Keep one guest field.",
            ),
            (
                "two_titles",
                [field.name for field in fields if field.title],
                "The fields {names} each have 'title'. Keep 'title' on one field.",
            ),
            (
                "two_statuses",
                [field.name for field in fields if field.is_status],
                "'{first}' already has 'status'. Keep 'status' on one field.",
            ),
            (
                "two_images",
                [field.name for field in fields if field.is_image],
                "'{record}' has two pictures. Keep 'image: true' on one file field.",
            ),
            (
                "two_repositories",
                [field.name for field in self.list_fields_of("repository")],
                "The fields {names} each have the type 'repository'. A record has at "
                "most one. Keep one of them.",
            ),
        ]
        for code, names, reason in rules:
            if len(names) > 1:
                raise PydanticCustomError(
                    code,
                    reason,
                    {"names": " and ".join(names), "first": names[0], "record": self.name},
                )
        return self

    def get_link_keys(self, records: dict[str, "Record"]) -> dict[str, str]:
        """The name of the key field of each linked record, by the name of the link field."""
        return {
            field.name: records[field.type].key_field.name
            for field in self.list_link_fields(records)
        }


class Value(Entry):
    """An input, an output, or one of their ``fields``."""

    optional: bool = False
    fields: Annotated[list["Value"], AfterValidator(refuse_a_name_twice)] = []

    @field_validator("type")
    @classmethod
    def refuse_record_only_types(cls, type_name: str | None) -> str | None:
        type_class = field_types.FieldType.by_key.get(type_name)
        if type_class and not type_class.is_given:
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

    @property
    def has_default(self) -> bool:
        """``default: null`` is a default."""
        return "default" in self.model_fields_set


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
        has_template = type(self.value) is str and bool(self.value)
        return super().is_typed or has_template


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
    # Each key is a keyword of ``BrowserSession``.
    headless: bool = False
    read_only: bool = False


class Instruction(Part):
    name: Slug
    description: str | None = None
    # With ``skills`` and no ``prompt``, the agent gets ``constants.SKILLS_PROMPT``.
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


class TakesAccess:
    # It declares no field: the order of the fields of a model is part of a fingerprint, so
    # each class declares ``access`` where it stands among its own.
    def list_access_services(self) -> set[str]:
        return {entry.partition(".")[0] for entry in self.access}


class WorkflowStep(TakesAccess, Part):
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

    def choose(self, by_key: dict[str, type]) -> type:
        """``by_key`` has a class for ``for_each``, for ``value`` and for each of
        ``STEP_KEYS``."""
        if self.for_each:
            return by_key["for_each"]
        return by_key[next((key for key in STEP_KEYS if getattr(self, key)), "value")]

    def get_label(self) -> str:
        return make_label(self.name)

    # A step shows one refusal. Pydantic runs these validators from the top and stops at the
    # first one that refuses, so their order decides which one.
    @model_validator(mode="after")
    def refuse_a_wrong_choice_of_keys(self) -> "WorkflowStep":
        keys = [key for key in STEP_KEYS if getattr(self, key)]
        if len(keys) > 1:
            raise PydanticCustomError(
                "step_keys",
                "The step has {keys}. A step has one of 'run', 'instruction', 'ask', 'uses', "
                "'call', 'fail' and 'remove'. Keep one of them.",
                {"keys": " and ".join(f"'{key}'" for key in keys)},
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
        has_only_values = self.outputs and all(output.value for output in self.outputs)
        if not (keys or has_only_values):
            raise PydanticCustomError(
                "step_keys",
                "The step has none of 'run', 'instruction', 'ask', 'uses', 'call', 'fail' "
                "and 'remove'. Add one of them, or give each output of the step a 'value'.",
            )
        return self

    @model_validator(mode="after")
    def refuse_a_wrong_call(self) -> "WorkflowStep":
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
        return self

    @model_validator(mode="after")
    def refuse_a_wrong_repeat(self) -> "WorkflowStep":
        if "repeat" in self.model_fields_set and not self.repeat:
            raise PydanticCustomError(
                "empty_repeat",
                "The step has an empty 'repeat'. Give 'until', 'every' and 'times', "
                "or remove 'repeat'.",
            )
        can_repeat = self.call or self.run
        if self.repeat and not can_repeat:
            raise PydanticCustomError(
                "repeat_without_call_or_run",
                "Only a step with 'call' or 'run' takes 'repeat'. Remove 'repeat'.",
            )
        return self

    @model_validator(mode="after")
    def refuse_a_wrong_ask(self) -> "WorkflowStep":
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
        return self

    @model_validator(mode="after")
    def refuse_a_wrong_uses(self) -> "WorkflowStep":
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
        return self

    @model_validator(mode="after")
    def refuse_keys_of_a_step_that_gives_no_value(self) -> "WorkflowStep":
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
        return self

    @model_validator(mode="after")
    def refuse_a_key_without_its_box(self) -> "WorkflowStep":
        if self.shell and not self.run:
            raise PydanticCustomError(
                "shell_without_run",
                "The step has 'shell' and no 'run'. Add 'run', or remove 'shell'.",
            )
        has_box = self.run or self.instruction
        if self.secrets and not has_box:
            raise PydanticCustomError(
                "secrets_without_box",
                "The step has 'secrets' and no box of its own. Only a step with 'run' or "
                "'instruction' takes 'secrets'. Remove 'secrets'.",
            )
        has_box_or_call = has_box or self.call
        if self.access and not has_box_or_call:
            raise PydanticCustomError(
                "access_without_box_or_call",
                "The step has 'access' and no box or call of its own. Only a step with 'run', "
                "'instruction' or 'call' takes 'access'. Remove 'access'.",
            )
        return self

    @model_validator(mode="after")
    def refuse_a_wrong_actor(self) -> "WorkflowStep":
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
    # A template of the id of the person that the workflow starts as, or of a list of such
    # ids, in place of the sender of the event.
    actor: str = pydantic.Field("", min_length=1)
    # A template of the key of what the run is about: the row of a workflow with a record, or
    # else an item of the sign-in of the event.
    subject: str = pydantic.Field("", min_length=1)
    inputs: dict[str, str] = {}


class Runs(Part):
    on_record_add: bool = False
    on_record_change: list[str] = []
    # A cron, or the name of a ``time`` field of the record, whose time starts the run on
    # the row.
    on_schedule: str | None = None
    on_workflow_finished: list[str] = []
    on_event: dict[str, EventRun] = {}
    on_demand: bool = False
    skip_unchanged: bool = False
    # None is a file with no 'overlap', where only a schedule must not start a second run.
    overlap: bool | None = None

    @property
    def cron(self) -> str | None:
        if self.on_schedule and is_cron(self.on_schedule):
            return self.on_schedule

    @property
    def time_field(self) -> str | None:
        if self.on_schedule and not is_cron(self.on_schedule):
            return self.on_schedule

    def must_not_overlap(self, *, is_by_schedule: bool) -> bool:
        """Whether a start makes no run while an earlier run of the workflow is queued or
        running, and replaces a run that waits at a question."""
        # ast-grep-ignore: rule-2
        return is_by_schedule if self.overlap is None else not self.overlap


class WorkflowPart(Part):
    """A workflow of an App file, or a Workflow file."""

    name: str
    # Only a workflow of an App file takes ``record`` and ``label``, and only a Workflow file
    # takes ``description``. All three are here so that a reader finds them on both.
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
        """``("workflow", <input>)`` or ``("record", <field>)``. None for a slug."""
        if self.agent and self.agent.startswith("{{"):
            root, _, name = self.agent[2:-2].strip().partition(".")
            return root, name

    @property
    def agent_source(self) -> str | None:
        if read := self.agent_read:
            root, name = read
            source = "input" if root == "workflow" else "field"
            return f"{source} '{name}'"

    @property
    def agent_source_label(self) -> str | None:
        read = self.agent_read
        if not read:
            return
        root, name = read
        source = "input" if root == "workflow" else "field"
        label = next(
            (entry.get_label() for entry in self.inputs if entry.name == name), make_label(name)
        )
        return f"{source} “{label}”"

    @property
    def can_request_changes(self) -> bool:
        """Each step of such a workflow reads ``workflow.note``, what the person wants
        changed."""
        return any(step.request_changes for step in self.steps)

    def get_label(self) -> str:
        return self.label or make_label(self.name)

    def get_start_label(self) -> str:
        label = self.get_label()
        return label if self.label or len(label) <= 30 else "Start now"

    def get_start_operation(self) -> str:
        # A Workflow file has hyphens in its name, and the name of a tool has none.
        return f"start_{self.name.replace('-', '_')}"

    def uses_instruction(self, name: str) -> bool:
        return any(step.instruction == name for step in self.steps)

    def list_user_sign_ins(self) -> frozenset[str]:
        actor_steps = [step for step in self.steps if step.actor]
        return frozenset().union(*(step.list_access_services() for step in actor_steps))

    def list_input_declarations(self, records: dict[str, Record]) -> dict[str, Entry | None]:
        """The part that types each input, by the name of the input. None for an input that
        no part types, which the check refuses."""
        fields = records[self.record].fields if self.record else []
        return {entry.name: entry.find_declaration(fields) for entry in self.inputs}

    def find_asked(
        self, name: str, records: dict[str, Record], givers: list[Entry]
    ) -> Entry | None:
        """The part that types ``name`` of an ``ask``. A name with a dot is a field that a
        link of the record reaches. None when no part types it."""
        path = name.split(".")
        if len(path) == 1:
            typed_entries = (entry for entry in [*givers, *self.inputs] if entry.is_typed)
            return next((entry for entry in typed_entries if entry.name == name), None)
        if record := records.get(self.record):
            return record.find_field(path, records)

    def list_text_outputs(self, instructions: "Iterable[Instruction]") -> list[str]:
        """The outputs that this file types as one text. An output that a Step file or a
        called Workflow file types is not among them."""
        by_name = {}
        for holder in [*self.steps, *instructions, self]:
            by_name |= {output.name: output for output in holder.outputs if output.is_typed}
        declarations = [by_name[output.name] for output in self.outputs if output.name in by_name]
        return [each.name for each in declarations if each.get_type().is_prose and not each.many]

    def find_asked_step(self, ask: dict) -> WorkflowStep | None:
        for step in self.steps:
            # A sign-in question keeps no ``step``. Its label is the label of the step.
            name, asked = step.name, ask.get("step")
            if "step" not in ask:
                name, asked = step.get_label(), ask.get("label")
            if step.ask and name == asked:
                return step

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
        used = [step_files[step.uses] for step in self.steps if step.uses in step_files]
        return get_fingerprint([self, *used])

    def list_named_files(self) -> set[str]:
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


def get_fingerprint(parts: list[Part]) -> str:
    # ``parts`` are all that decides the checkpoints of a run. Without the defaults, a new
    # key of the format changes no fingerprint.
    declared = "".join(part.model_dump_json(exclude_defaults=True) for part in parts)
    return hashlib.sha256(declared.encode()).hexdigest()


def iterate_service_names(value: JsonValue, key: str) -> Iterator[str]:
    match value:
        case str() if key in constants.SERVICE_KEYS:
            yield value.partition(".")[0]
        case dict():
            if key == "on_event":
                yield from (name.partition(".")[0] for name in value)
            for name, inner_value in value.items():
                # The arguments of a call, the maps of a ``value`` and the filter of a
                # counted field hold the data of the author. A key such as ``type`` names
                # no service there.
                if name not in ("arguments", "value", "where"):
                    yield from iterate_service_names(inner_value, name)
        case list():
            for inner_value in value:
                yield from iterate_service_names(inner_value, key)


class Manifest(Part):
    api_version: Literal["druks/v1"]

    def get_fingerprint(self, step_files: dict[str, "Step"]) -> str:
        """Only a Workflow file reads ``step_files``."""
        return get_fingerprint([self])

    def list_named_files(self) -> set[str]:
        return set()

    def list_named_services(self) -> set[str]:
        """Each name that can be the slug of a service. Not each one is: ``text`` is a type,
        and an event can belong to an app."""
        return set(iterate_service_names(self.model_dump(), ""))

    def list_workflows(self) -> dict[str, WorkflowPart]:
        """By the kind of their runs: ``<app>.<name>`` for a workflow of an App file, and
        the name of a Workflow file."""
        return {}

    def list_instructions(self) -> "dict[str, Instruction | Step]":
        """By their ids in the registry: ``<file>.<name>``, or the name of a Step file with a
        ``prompt``."""
        return {}

    @property
    def records_by_name(self) -> dict[str, Record]:
        return {}

    @property
    def instructions_by_name(self) -> dict[str, Instruction]:
        return {}


class HoldsInstructions:
    def list_instructions(self) -> dict[str, Instruction]:
        return {f"{self.name}.{instruction.name}": instruction for instruction in self.instructions}

    @property
    def instructions_by_name(self) -> dict[str, Instruction]:
        return {instruction.name: instruction for instruction in self.instructions}


class Channel(Part):
    instructions: str = ""
    apps: Annotated[list[str], AfterValidator(keep_each_once)] = []


class Agent(Manifest):
    kind: Literal["Agent"]
    name: AgentSlug
    label: Annotated[str, pydantic.StringConstraints(strip_whitespace=True, min_length=1)]
    description: str
    skills: Annotated[list[str], AfterValidator(keep_each_once)] = []
    services: Annotated[list[str], AfterValidator(keep_each_once)] = []
    parent: AgentSlug | None = None
    channels: dict[Literal["phone", "whatsapp", "slack"], Channel] = {}
    # The text below the keys of the file.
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


class App(HoldsInstructions, Manifest):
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
    # The id of an instruction and the kind of a workflow hold its name, so a name is here once.
    instructions: Annotated[list[Instruction], AfterValidator(refuse_a_name_twice)] = []
    workflows: Annotated[list[AppWorkflow], AfterValidator(refuse_a_name_twice)] = []
    python: PackageName | None = None

    def list_named_files(self) -> set[str]:
        return {name for workflow in self.workflows for name in workflow.list_named_files()}

    def list_named_services(self) -> set[str]:
        # A type can be a record, and a record can have the slug of a service.
        return super().list_named_services() - self.records_by_name.keys()

    def list_workflows(self) -> dict[str, WorkflowPart]:
        return {f"{self.name}.{workflow.name}": workflow for workflow in self.workflows}

    @property
    def records_by_name(self) -> dict[str, Record]:
        return {record.name: record for record in self.records}

    @property
    def fields_by_name(self) -> dict[str, Field]:
        return {field.name: field for field in self.fields}

    @property
    def subjects(self) -> set[str]:
        return {workflow.record for workflow in self.workflows if workflow.record}

    def list_listed_subjects(self, record: Record) -> list[str]:
        """In the order of their tabs on the page of a row."""
        subjects = self.subjects
        return [field.type for field in record.fields if field.lists_rows(subjects)]

    def has_activity(self, record: Record) -> bool:
        """Whether the page of a row of ``record`` has the Activity tab."""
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
        records = self.records_by_name
        holders = [(None, self.fields), *((record, record.fields) for record in self.records)]
        ends = set()
        for holder, fields in holders:
            for field in fields:
                # Only a counted field takes ``days``.
                if field.days:
                    visited, _ = field.find_count_path(holder, records)
                    ends.add(visited[-1].name)
        return ends

    @property
    def navigable_names(self) -> set[str]:
        # Only a record with row pages has a list.
        pages = self.records_with_pages
        return {record.name for record in self.records if record.name in pages} | {
            view.name for view in self.views
        }

    @property
    def navigation_names(self) -> list[str]:
        if self.navigation:
            return self.navigation
        # Without ``navigation``, a record that another record lists has no entry.
        pages = self.records_with_pages
        listed = {field.type for record in self.records for field in record.fields if field.many}
        return [
            record.name
            for record in self.records
            if record.name in pages and record.name not in listed
        ]

    @property
    def navigation_record_names(self) -> list[str]:
        pages = self.records_with_pages
        return [name for name in self.navigation_names if name in pages]

    @property
    def overview_workflows(self) -> list[AppWorkflow]:
        return [
            workflow
            for workflow in self.workflows
            if not workflow.record and workflow.runs.on_demand
        ]

    def list_start_workflows(self, record: Record) -> list[AppWorkflow]:
        return [
            workflow
            for workflow in self.workflows
            if workflow.record == record.name and workflow.runs.on_demand
        ]

    def list_add_workflows(self, record: Record) -> list[AppWorkflow]:
        return [
            workflow
            for workflow in self.workflows
            if workflow.record == record.name and workflow.runs.on_record_add
        ]

    def list_saving_records(self, event: str) -> list[Record]:
        return [
            record for record in self.records if record.saves and event in record.saves.on_event
        ]

    def list_record_actions(self, record: Record) -> list[str]:
        is_subject = record.name in self.subjects
        given = {
            # Only events add the rows of a record with ``saves``.
            "add": is_subject and not record.saves,
            "edit": bool(record.list_edit_fields(self.records_by_name)),
            "remove": is_subject,
            "list": True,
        }
        return [action for action, is_given in given.items() if is_given]

    def list_guest_operations(self) -> list[str]:
        guest_records = {record.name: record for record in self.records if record.guest_field}
        operations = []
        for record in guest_records.values():
            operations += map(record.get_operation, self.list_record_actions(record))
        operations += [
            workflow.get_start_operation()
            for workflow in self.workflows
            if workflow.runs.on_demand and workflow.record in guest_records
        ]
        return operations

    @property
    def has_overview(self) -> bool:
        return len(self.navigation_names) > 1 or bool(self.overview_workflows)


class Workflow(WorkflowPart, HoldsInstructions, Manifest):
    kind: Literal["Workflow"]
    name: PoolName
    instructions: Annotated[list[Instruction], AfterValidator(refuse_a_name_twice)] = []

    # A Workflow file keeps nothing between two starts, so it has no record. It refuses each
    # key that needs one in a field validator. A field validator runs before the rules of
    # ``WorkflowPart``, so the refusal says what a Workflow file can do about it.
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

    def list_workflows(self) -> dict[str, WorkflowPart]:
        return {self.name: self}


class Step(TakesAccess, Manifest):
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

    def list_instructions(self) -> "dict[str, Step]":
        return {self.name: self} if self.prompt else {}

    @model_validator(mode="after")
    def refuse_a_wrong_mix(self) -> "Step":
        if bool(self.run) == bool(self.prompt):
            raise PydanticCustomError(
                "step_keys",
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
    # The HTTP header that carries the secret alone, from the client of the service and from
    # the secrets proxy of a box.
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
        if not secrets:
            raise PydanticCustomError(
                "no_secret",
                "A Service file has no secret, so its card has nothing to paste. Add a secret.",
            )
        return secrets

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
    name: Slug
    # The type of the input that a workflow reads the field with.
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
    name: str
    label: str | None = None
    # The field that identifies the item of one event, such as an email. A run that the event
    # starts on a sign-in is about that item.
    key: Slug | None = None
    # The field that shows the item to a person.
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


class Watcher(TakesAccess, Manifest):
    kind: Literal["Watcher"]
    name: PoolName
    description: str | None = None
    watches: str
    # What the watcher needs of the polled sign-in, written as the ``access`` of a step.
    # The token of the client is the token of the whole sign-in.
    access: list[str] = []
    runs: WatcherRuns
    emits: Emits
    # Python that defines ``poll``, which Druks calls with the client of ``watches``.
    run: str | None = None
    call: ServiceCall | None = None
    # The other arguments of ``call`` or of ``poll``, by name.
    arguments: dict[str, JsonValue] = pydantic.Field({}, alias="with")

    @model_validator(mode="after")
    def refuse_a_wrong_mix(self) -> "Watcher":
        if bool(self.run) == bool(self.call):
            raise PydanticCustomError(
                "watcher_keys",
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
