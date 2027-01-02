import json
from collections.abc import Iterator, Sequence
from typing import Self

import pydantic

from druks.manifests import field_types, spec
from druks.manifests.exceptions import Refusal
from druks.manifests.python_types import value_type

from .base import Check
from .template import Uses, ValueTemplateCheck, list_templates


class EntryCheck(Check):
    def __init__(self, parent: Check, place: str, entry: spec.Entry) -> None:
        super().__init__(parent, place)
        self.entry = entry

    @classmethod
    def list_checks(cls, parent: Check, place: str, entries: Sequence[spec.Entry]) -> list[Self]:
        return [cls(parent, f"{place}.{index}", entry) for index, entry in enumerate(entries)]

    def check_type(self) -> Iterator[Refusal]:
        entry, records, installation = self.entry, self.records, self.installation
        type_names = {*field_types.FieldType.by_key, *records, *installation.secret_fields}
        if entry.type and entry.type not in type_names:
            yield self.refuse(
                "type",
                f"'{entry.type}' names no type, no record of the app and no service. Use "
                f"{', '.join(field_types.FieldType.by_key)}, or the name of a record or a service.",
            )
        elif (
            entry.links_to_row(records)
            # A record named like a service is refused by its name.
            and entry.type not in installation.secret_fields
            and not records[entry.type].key_field
        ):
            # A value that links to one row holds the key of the row.
            yield self.refuse(
                "type",
                f"'{entry.name}' links to the record '{entry.type}', and '{entry.type}' has "
                "no key, so no value names one of its rows. Give "
                f"'{entry.type}' a field with 'key: true'.",
            )
        elif entry.type in installation.granted_account_services:
            if entry.choices:
                yield self.refuse(
                    "choices",
                    f"'{entry.name}' has 'choices', and the accounts of the service "
                    f"'{entry.type}' are its choices. Remove 'choices'.",
                )
        elif (
            entry.type in installation.secret_fields
            and entry.type not in installation.sign_in_services
        ):
            yield self.refuse(
                "type",
                f"'{entry.type}' is a service that nobody signs in to and that lists no "
                "accounts, so it cannot type a field. Type the field with a service that "
                "people sign in to, or with one that lists accounts.",
            )
        elif entry.type in records and records[entry.type].holds_a_sign_in(records):
            yield self.refuse(
                "type",
                f"'{entry.name}' is typed with the record '{entry.type}', and the key of "
                f"'{entry.type}' is a sign-in. A row with a sign-in belongs to the person who "
                "signed in, so no other row and no value names it. Type "
                f"'{entry.name}' with another record, or make '{entry.type}' the record of "
                "the workflow.",
            )

    def check_value(self) -> Iterator[Refusal]:
        yield from self.check_type()
        for check in EntryCheck.list_checks(self, "fields", self.entry.fields):
            if not check.entry.is_typed:
                yield check.refuse(
                    "",
                    f"The field '{check.entry.name}' has no type. Give it a 'type', 'choices' "
                    "or 'fields'.",
                )
            yield from check.check_value()

    def check_no_file(self, holder: str) -> Iterator[Refusal]:
        if self.entry.type == "file":
            yield self.refuse(
                "type",
                f"'{self.entry.name}' has the type 'file', and {holder} holds no file. Druks "
                f"stores each file for an app, and {holder} belongs to none. Give "
                f"'{self.entry.name}' another type, or move it to a workflow of an App file.",
            )
        for check in EntryCheck.list_checks(self, "fields", self.entry.fields):
            yield from check.check_no_file(holder)


class InputCheck(EntryCheck):
    def check_default(self, declaration: spec.Entry) -> Iterator[Refusal]:
        entry = self.entry
        # Records that list each other have a refusal of their own.
        if not entry.has_default or declaration.has_endless_rows(self.records):
            return
        # The file gives a default as JSON. Strict JSON takes a time as a text, and refuses a
        # number as a text.
        try:
            pydantic.TypeAdapter(value_type(declaration, self.records) | None).validate_json(
                json.dumps(entry.default), strict=True
            )
        except pydantic.ValidationError:
            yield self.refuse(
                "default",
                f"The default {json.dumps(entry.default)} of the input '{entry.name}' does not "
                "fit its type, its choices or its limits. Give a default that fits, or remove "
                "it.",
            )

    def check_sign_in(self) -> Iterator[Refusal]:
        entry = self.entry
        if entry.type not in self.installation.sign_in_services:
            return
        if entry.has_default:
            yield self.refuse(
                "default",
                f"The input '{entry.name}' is typed with the service '{entry.type}' and "
                "has a default. A default would name the sign-in of one person for "
                "each person who starts the workflow. Remove the default.",
            )
        if entry.many:
            yield self.refuse(
                "many",
                f"The input '{entry.name}' is typed with the service '{entry.type}' and "
                "holds more than one sign-in. A box holds one sign-in of a service. "
                "Remove 'many'.",
            )


class OutputCheck(EntryCheck):
    def check_sign_in(self, sign_ins: dict[str, str]) -> Iterator[Refusal]:
        entry = self.entry
        # An answer writes the value with its name, such as the key of the record. So an
        # answer with a name of ``sign_ins`` would name a sign-in.
        if entry.type in self.installation.sign_in_services or entry.name in sign_ins:
            yield self.refuse(
                "",
                f"The output '{entry.name}' would give a sign-in, and only the person who "
                "signed in names a sign-in. Give the output another name and another type.",
            )

    def check_templates(self, declaration: spec.Entry | None, uses: Uses) -> Iterator[Refusal]:
        """``declaration`` is the part that gives the type of the output. It is None when no
        part does, and the output takes its own refusal for that."""
        output = self.entry
        for place, text in list_templates(output.value, "value"):
            yield from ValueTemplateCheck(self, place, text, uses).list_refusals()

        if type(output.value) is not list or not declaration:
            return
        if not declaration.lists_rows(self.records):
            yield self.refuse(
                "value",
                f"A list of maps gives rows, and the output '{output.name}' does not list "
                "the rows of a record. Give the output the name of a 'many' field that "
                "lists a record, or give 'value' one text.",
            )
            return
        record = self.records[declaration.type]
        for index, row in enumerate(output.value):
            for name in row:
                yield from self.check_stored_field(
                    record, name, f"value.{index}.{name}", is_write=True
                )
            for name in sorted(row.keys() - record.fields_by_name.keys()):
                yield self.refuse(
                    f"value.{index}.{name}",
                    f"The record '{record.name}' has no field '{name}'. "
                    f"Name a field of '{record.name}'.",
                )

    def check_writes(self, declaration: spec.Entry) -> Iterator[Refusal]:
        output = self.entry
        listed = self.records.get(declaration.type) if declaration.many else None
        if output.value:
            yield self.refuse(
                "writes",
                f"The output '{output.name}' has 'writes' and 'value'. 'writes' names the "
                "fields that the agent gives, and Druks fills a 'value' with no agent. "
                "Remove 'writes'.",
            )
            return
        if not (listed and listed.key_field):
            yield self.refuse(
                "writes",
                f"The output '{output.name}' has 'writes', and it is no 'many' output of "
                "a record with a key. Druks finds each row that the agent writes by its "
                "key. Remove 'writes'.",
            )
            return
        fields = listed.fields_by_name
        for name in output.writes:
            field = fields.get(name)
            if not field:
                yield self.refuse(
                    "writes",
                    f"'writes' names '{name}', and the record '{listed.name}' has no "
                    f"field with that name. Name a field of '{listed.name}'.",
                )
            elif field.key:
                yield self.refuse(
                    "writes",
                    f"'writes' names '{name}', the key of '{listed.name}'. The agent "
                    f"gives the key of each row. Remove '{name}' from 'writes'.",
                )
            elif field.type == "approval":
                yield self.refuse(
                    "writes",
                    f"'writes' names '{name}', an approval. A step cannot write an "
                    f"approval. Remove '{name}' from 'writes'.",
                )
            else:
                yield from self.check_stored_field(listed, name, "writes", is_write=True)
