"""The templates of a manifest file, and the values that each one can read."""

from abc import ABC, abstractmethod
from collections.abc import Iterator

import jinja2
from jinja2 import meta, nodes
from pydantic import JsonValue

from druks.manifests import constants, spec
from druks.manifests.exceptions import Refusal
from druks.prompts.filters import add_regex_filters, compile_pattern

from .base import Check

# The record of each step that fills a template, and the names that the step can read under
# ``workflow``.
Uses = list[tuple[spec.Record | None, set[str]]]


def list_templates(value: JsonValue, key: str) -> Iterator[tuple[str, str]]:
    """Each text inside the JSON ``value`` at ``key``, each a template, with the key of its
    place, such as ``with.post.posts.0.content``."""
    match value:
        case str():
            yield key, value
        case dict():
            for name, inner_value in value.items():
                yield from list_templates(inner_value, f"{key}.{name}")
        case list():
            for index, inner_value in enumerate(value):
                yield from list_templates(inner_value, f"{key}.{index}")


class TemplateCheck(Check, ABC):
    """The check of one template. ``template`` is the template as Jinja read it, and None when
    Jinja cannot read the text. ``undeclared`` holds the names it reads that Jinja does not
    give. A name that the template sets itself, such as the name of a loop, is not one. Each
    subclass says which values its template can read."""

    def __init__(self, parent: Check, place: str, text: str) -> None:
        super().__init__(parent, place)
        self.template = None
        self.undeclared = set()
        self.syntax_error = None
        environment = jinja2.Environment()
        add_regex_filters(environment)
        try:
            template = environment.parse(text)
            # Jinja finds a filter or a test that does not exist only here.
            self.undeclared = meta.find_undeclared_variables(template) - set(environment.globals)
            self.template = template
        except jinja2.TemplateSyntaxError as error:
            self.syntax_error = error

    def list_refusals(self) -> Iterator[Refusal]:
        if self.syntax_error:
            reason = self.syntax_error.message.rstrip(".")
            yield self.refuse(
                "", f"Line {self.syntax_error.lineno} is not a template: {reason}. Correct it."
            )
        else:
            yield from self.check_syntax()
            yield from self.check_reads()

    def check_syntax(self) -> Iterator[Refusal]:
        """Python compiles each literal pattern, and no line reads another template."""
        for call in self.template.find_all(nodes.Filter):
            match call:
                case nodes.Filter(name="regex_search", args=[nodes.Const(value=str() as pattern)]):
                    try:
                        compile_pattern(pattern)
                    except jinja2.TemplateRuntimeError as error:
                        yield self.refuse("", f"Line {call.lineno}: {error}. Correct the pattern.")
        others = (nodes.Include, nodes.Import, nodes.FromImport, nodes.Extends)
        for other in self.template.find_all(others):
            yield self.refuse("", f"Line {other.lineno} reads another template. Remove the line.")

    @abstractmethod
    def check_reads(self) -> Iterator[Refusal]:
        """Something gives each value that the template reads."""


class PlainFieldTemplateCheck(TemplateCheck):
    """A template that reads only ``fields`` with one plain value, by name as
    ``root.<name>``: the line under a number of ``metrics``, and the ``url`` of a record."""

    def __init__(
        self, parent: Check, place: str, text: str, root: str, fields: dict[str, spec.Field]
    ) -> None:
        super().__init__(parent, place, text)
        self.root = root
        self.fields = fields

    def check_reads(self) -> Iterator[Refusal]:
        root = self.root
        for name in sorted(self.undeclared - {root}):
            yield self.refuse("", f"'{name}' names nothing here. Read a field as {root}.<name>.")
        field_roots = {
            id(read.node)
            for read in self.template.find_all((nodes.Getattr, nodes.Getitem))
            if spec.split_read(read)[0] == root
        }
        for read in self.template.find_all(nodes.Name):
            if read.name == root and read.ctx == "load" and id(read) not in field_roots:
                yield self.refuse("", f"Read each field by name as {root}.<name>.")
        for name in sorted(spec.get_field_reads(self.template, root)):
            if name not in self.fields:
                yield self.refuse(
                    "", f"The {root} has no field '{name}'. Read a field as {root}.<name>."
                )
            elif not self.fields[name].holds_one_plain_value:
                yield self.refuse(
                    "",
                    f"This text cannot read '{root}.{name}'. Read a field that holds one "
                    "text, number, true or false, or time.",
                )


class EventTemplateCheck(TemplateCheck):
    """A template of ``onEvent``, which reads the fields of ``event``."""

    def __init__(self, parent: Check, place: str, text: str, event: str) -> None:
        super().__init__(parent, place, text)
        self.event = event
        self.fields = self.installation.events[event]

    def check_reads(self) -> Iterator[Refusal]:
        for root in sorted(self.undeclared - constants.EVENT_ROOTS):
            yield self.refuse(
                "",
                f"'{root}' names nothing. Read only event, now, duration and time. "
                f"Name a field of '{self.event}' as event.<name>.",
            )
        for field in sorted(spec.get_field_reads(self.template, "event") - self.fields):
            yield self.refuse(
                "",
                f"The event '{self.event}' has no field '{field}'. Its fields are: "
                f"{', '.join(sorted(self.fields)) or 'none'}.",
            )


class ValueTemplateCheck(TemplateCheck):
    """A prompt, or the template of a value. It reads only ``record``, ``workflow``,
    ``workspace``, ``now``, ``duration`` and ``time``, and a ``workflow.<name>`` or a
    ``record.<name>`` that one step of ``uses`` has. A step that lacks a value reads it as
    empty. Only ``where`` has ``listed``, the record that the field in ``remove`` lists, and
    only it reads the fields of that record as ``row.<name>``."""

    def __init__(
        self, parent: Check, place: str, text: str, uses: Uses, listed: spec.Record | None = None
    ) -> None:
        super().__init__(parent, place, text)
        self.uses = uses
        self.listed = listed

    def check_reads(self) -> Iterator[Refusal]:
        if self.listed:
            yield from self.check_row_reads()
        roots = constants.ROOTS | {"row"} if self.listed else constants.ROOTS
        for name in sorted(self.undeclared - roots):
            yield self.refuse(
                "",
                f"'{name}' names nothing. A prompt or a value reads only record, workflow, "
                "workspace, now, duration and time. Name a field as record.<name>, and an input "
                "or an earlier output as workflow.<name>.",
            )
        reads = list(self.template.find_all(nodes.Getattr))
        # ``record.product.profile`` holds ``record.product``. Only the whole read counts.
        held = {id(read.node) for read in reads}
        for read in reads:
            if id(read) in held:
                continue
            root, path = spec.split_read(read)
            if root == "workflow":
                is_given = any(path[0] in values for _, values in self.uses)
            elif root == "record":
                for record, _ in self.uses:
                    yield from self.check_stored_field(record, ".".join(path), "")
                is_given = any(
                    record and record.has_path(path, self.records) for record, _ in self.uses
                )
            else:
                continue
            if not is_given:
                yield self.refuse(
                    "",
                    f"'{root}.{'.'.join(path)}' names a value that no input, field or "
                    "earlier output gives. Name an input or an earlier output as "
                    "workflow.<name>, and a field of the record as record.<name>.",
                )

    def check_row_reads(self) -> Iterator[Refusal]:
        fields = self.listed.fields_by_name
        for name in sorted(spec.get_field_reads(self.template, "row")):
            yield from self.check_stored_field(self.listed, name, "")
            if name not in fields:
                yield self.refuse(
                    "",
                    f"The record '{self.listed.name}' has no field '{name}'. "
                    f"Name a field of '{self.listed.name}' as row.<name>.",
                )


class OnEventCheck(Check):
    """The check of ``on_event``, the ``onEvent`` of a workflow or of the ``saves`` of a
    record: each event exists, and its templates read only its fields."""

    def __init__(self, parent: Check, place: str, on_event: dict[str, spec.OnEvent]) -> None:
        super().__init__(parent, place)
        self.on_event = on_event

    def list_refusals(self) -> Iterator[Refusal]:
        for name, event in self.on_event.items():
            if name not in self.installation.events:
                yield self.refuse(
                    "",
                    f"'{name}' names no event. Name an event that a webhook of Druks "
                    "publishes, such as github.repo_pushed, or the event of a Watcher file.",
                )
                continue
            for place, text in list_templates(event.model_dump(exclude_unset=True), name):
                yield from EventTemplateCheck(self, place, text, name).list_refusals()
