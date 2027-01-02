"""The fields of a record and of the app, and the numbers that Druks counts."""

import json
from collections.abc import Generator, Iterator
from functools import cached_property

import pydantic

from druks.manifests import constants, field_types, spec
from druks.manifests.exceptions import ManifestError, Refusal
from druks.manifests.python_types import value_type

from .base import Check
from .entry import EntryCheck
from .template import PlainFieldTemplateCheck


class FieldCheck(EntryCheck):
    def __init__(self, parent: Check, place: str, field: spec.Field, record: spec.Record) -> None:
        super().__init__(parent, place, field)
        self.record = record

    def list_refusals(self) -> Iterator[Refusal]:
        field = self.entry
        if field.is_status and self.record.name not in self.file.manifest.subjects:
            yield self.refuse(
                "status",
                f"No workflow works on '{self.record.name}'. Remove 'status' or give the "
                "record a workflow.",
            )
        yield from self.check_type()
        if field.is_status:
            yield from self.check_status()
        yield from self.check_look()
        yield from self.check_covers()
        if field.preview:
            yield from self.check_preview()
        if not field.is_counted and len(field.name) > constants.LONGEST_NAME:
            yield self.refuse(
                "name",
                f"The field '{field.name}' makes a column of that name, and Postgres keeps "
                f"only {constants.LONGEST_NAME} characters of a name. Give the field a shorter "
                "name.",
            )
        yield from self.check_rows()

    def check_status(self) -> Iterator[Refusal]:
        field = self.entry
        if field.is_counted:
            yield self.refuse(
                "status", "A counted field holds a number. Put 'status' on a text field."
            )
        elif field.many:
            yield self.refuse("status", "A status holds one text. Remove 'many'.")
        elif field.key or field.title:
            yield self.refuse(
                "status", "A key or title names the row. Put 'status' on a separate text field."
            )
        elif field.held_type != "text":
            yield self.refuse(
                "status",
                f"'{field.name}' has type '{field.type}'. Give the status field type 'text'.",
            )

    def check_look(self) -> Iterator[Refusal]:
        """``image``, ``hidden`` and ``title`` fit what the field holds."""
        field = self.entry
        if field.is_image and field.type != "file":
            yield self.refuse(
                "image",
                f"'{field.name}' holds no file. Put 'image' on a field of type 'file'.",
            )
        is_always_shown = (
            field.key or field.title or field.is_status or field.is_image or field.editable
        )
        if field.is_hidden and (is_always_shown or field.lists_rows(self.records)):
            yield self.refuse(
                "hidden",
                "Druks always shows a key, a title, a status, a picture, an editable field and a "
                "list of rows. Remove 'hidden'.",
            )
        if field.title and (field.many or not field.get_type(self.records).can_title):
            yield self.refuse(
                "title", "A title names one row. Give it a single text, slug or repository."
            )

    def check_covers(self) -> Iterator[Refusal]:
        types = {each.name: each.get_type(self.records) for each in self.record.stored_fields}

        for name in self.entry.covers:
            covered_type = types.get(name)

            if covered_type and covered_type.is_person:
                yield self.refuse(
                    "of",
                    f"An approval cannot cover the {covered_type.name} field '{name}'. "
                    "Remove it from 'of'.",
                )
            elif not covered_type or not covered_type.can_be_approved:
                yield self.refuse(
                    "of",
                    f"'{name}' is no plain field of '{self.record.name}'. "
                    "Name a plain field or a file of that record.",
                )

    def check_preview(self) -> Iterator[Refusal]:
        """The service of the field has a drawing, and ``preview`` fills inputs of it."""
        field = self.entry
        service = self.installation.granted_account_services.get(field.type)
        inputs = service.preview_inputs if service else {}
        if not inputs:
            yield self.refuse(
                "preview",
                f"The shell has no drawing of what '{field.name}' holds. Put 'preview' "
                "on a field that holds accounts of a service with a drawing, or remove it.",
            )
            return
        stored = {each.name: each for each in self.record.stored_fields}
        for part, names in field.preview.items():
            types = inputs.get(part)

            if not types:
                yield self.refuse(
                    f"preview.{part}",
                    f"The drawing of '{field.type}' takes {', '.join(inputs)}. Remove '{part}'.",
                )
                continue
            for name in names:
                named = stored.get(name)

                if not named or named.many or named.held_type not in types:
                    yield self.refuse(
                        f"preview.{part}",
                        f"'{name}' is no {' or '.join(types)} field of '{self.record.name}'. "
                        "Name a single field of that type.",
                    )

    def check_rows(self) -> Iterator[Refusal]:
        """What the field says of other rows, and of the person whom a row belongs to."""
        field, record, records = self.entry, self.record, self.records
        if field.lists_rows(records):
            first = record.find_list_of(records[field.type])
            if first is not field:
                yield self.refuse(
                    "",
                    f"The fields '{first.name}' and '{field.name}' both list the record "
                    f"'{field.type}'. A listed row names only the row that lists it, so "
                    "the two fields would hold the same rows. Keep one of the two, or "
                    "list another record.",
                )
            if record.holds_a_sign_in(records):
                yield self.refuse(
                    "",
                    f"The field '{field.name}' lists the record '{field.type}', and the "
                    f"key of '{record.name}' is a sign-in. A listed row would belong to "
                    "the person who signed in, and only the row with the sign-in names "
                    f"that person. Remove 'many', or give '{field.type}' a sign-in key of "
                    "its own.",
                )
        if field.type in self.installation.sign_in_services and not field.key:
            yield self.refuse(
                "",
                f"The field '{field.name}' is typed with the service '{field.type}' "
                "and is no key. A row with a sign-in belongs to the person who signed "
                "in, so the sign-in names the row. Make it the key of "
                f"'{record.name}', or move it to a record of its own.",
            )
        if field.key and field.type in records:
            yield self.refuse(
                "",
                f"The key '{field.name}' has the record '{field.type}' as its "
                "type. A key is a value of the row itself, not a link to another "
                "row. Give the key a type such as 'slug' or 'text'.",
            )
        if field.many and field.type == record.name:
            yield self.refuse(
                "",
                f"The field '{field.name}' lists the record '{record.name}' that "
                "holds it. A row cannot belong to a row of its own record. List "
                "another record.",
            )


class CountedFieldCheck(Check):
    """The check of the path, the filters and the ``days`` of the counted ``field`` of
    ``holder``, which is None for a field of the app."""

    def __init__(
        self, parent: Check, place: str, field: spec.Field, holder: spec.Record | None
    ) -> None:
        super().__init__(parent, place)
        self.field = field
        self.holder = holder

    def list_refusals(self) -> Generator[Refusal, None, set[str]]:
        """It returns the counted fields that the field reads, as ``<record>.<field>``."""
        try:
            visited, last_field = self.field.find_count_path(self.holder, self.records)
        except ManifestError as error:
            yield self.refuse(self.field.count_key, str(error))
            return set()

        target = visited[-1]
        reads = set()
        if self.field.days:
            yield from self.check_days(target)
        if last_field and last_field.is_counted:
            reads.add(f"{target.name}.{last_field.name}")
        for name in self.field.where:
            reads |= yield from self.check_filter(target, name)
        return reads

    def check_days(self, target: spec.Record) -> Iterator[Refusal]:
        """``days`` reads when Druks added a row. An answer adds each row of a list with no key
        again, and with it the rows that it lists."""
        above = [target]
        # Records that list each other have a refusal of their own.
        seen = set()
        while above:
            listed = above.pop()
            if listed.name in seen:
                continue
            seen.add(listed.name)
            owners = [record for record in self.records.values() if record.find_list_of(listed)]
            if owners and not listed.key_field:
                yield self.refuse(
                    "days",
                    f"The record '{listed.name}' has no key, so an answer replaces all the rows "
                    f"of its list, and 'days' counts each row of '{target.name}' as new. Give "
                    f"'{listed.name}' a field with 'key: true'.",
                )
            above.extend(owners)

    @cached_property
    def compared_kinds(self) -> dict[str, str]:
        """What a filter compares a value of each type as. It compares a text, a number, true
        or false, or a link to a row."""
        kinds = {
            name: type_class.compared_as
            for name, type_class in field_types.TYPES.items()
            if type_class.compared_as
        }
        account_services = self.installation.granted_account_services
        accounts = dict.fromkeys(account_services, field_types.AccountType.compared_as)
        return kinds | accounts | {name: name for name in self.records}

    def check_filter(self, target: spec.Record, name: str) -> Generator[Refusal, None, set[str]]:
        """The filter ``name`` of ``where`` compares a field of ``target`` with a value of its
        kind. It returns the counted fields that the filter reads."""
        holder, kinds, reads = self.holder, self.compared_kinds, set()
        column = target.fields_by_name.get(name)

        if not column or column.many or column.held_type not in kinds:
            yield self.refuse(
                f"where.{name}",
                f"'{name}' names no value of '{target.name}' that a filter compares. Name "
                f"a field of '{target.name}' that holds a text, a number, true or false, "
                "or a link to a row.",
            )
            return reads
        if column.is_counted:
            reads.add(f"{target.name}.{name}")
        try:
            expected = self.field.get_where_value(name, holder)
        except ManifestError as error:
            yield self.refuse(f"where.{name}", str(error))
            return reads
        if type(expected) is spec.Field:
            if expected.is_counted:
                reads.add(f"{holder.name}.{expected.name}")
            # A list of rows matches a link to one of them.
            is_list = expected.lists_rows(self.records)
            is_one_kind = kinds.get(expected.held_type) == kinds[column.held_type]
            if not is_one_kind or (expected.many and not is_list):
                yield self.refuse(
                    f"where.{name}",
                    f"'{name}' of '{target.name}' and '{expected.name}' of '{holder.name}' "
                    "do not compare. Compare a text with a text, a number with a number, "
                    "and a link with a link to the same record or with a list of it.",
                )
            return reads
        try:
            pydantic.TypeAdapter(value_type(column, self.records)).validate_json(
                json.dumps(expected), strict=True
            )
        except pydantic.ValidationError:
            yield self.refuse(
                f"where.{name}",
                f"The value {json.dumps(expected)} does not fit the field '{name}' of "
                f"'{target.name}'. Give a value of its type and its choices.",
            )
        return reads


class MetricsCheck(Check):
    """The check of ``metrics`` of ``holder``, the app or a record. An entry names a field of
    the holder that a list shows in a cell, and ``metrics`` names a field once. Its description
    reads only ``root``, ``app`` or ``record``, and through it each field that holds one plain
    value."""

    def __init__(self, parent: Check, holder: spec.App | spec.Record, root: str) -> None:
        super().__init__(parent, "metrics")
        self.holder = holder
        self.root = root

    def list_refusals(self) -> Iterator[Refusal]:
        root, fields = self.root, self.holder.fields_by_name
        names = [metric.field for metric in self.holder.metrics]

        for index, metric in enumerate(self.holder.metrics):
            if metric.field not in fields:
                yield self.refuse(
                    f"{index}.field",
                    f"The {root} has no field '{metric.field}'. Name a field of the {root}.",
                )
            elif fields[metric.field].get_type(self.records).is_document:
                yield self.refuse(
                    f"{index}.field",
                    f"'{metric.field}' holds markdown. Name a field that a list column can show.",
                )
            elif metric.field in names[:index]:
                yield self.refuse(
                    f"{index}.field", f"'{metric.field}' occurs twice in metrics. Name it once."
                )
            yield from PlainFieldTemplateCheck(
                self, f"{index}.description", metric.description, root, fields
            ).list_refusals()
