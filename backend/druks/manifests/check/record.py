from collections.abc import Iterator
from functools import cached_property

from druks.apps.base import RESERVED_SEGMENTS
from druks.manifests import constants, spec
from druks.manifests.exceptions import Refusal
from druks.models import snake_name
from druks.ui.constants import ABSOLUTE_URL

from .base import Check
from .field import FieldCheck, MetricsCheck
from .template import OnEventCheck, PlainFieldTemplateCheck
from .view import TableCheck, ViewCheck


class RecordCheck(Check):
    def __init__(self, parent: Check, number: int, record: spec.Record) -> None:
        super().__init__(parent, f"records.{number}")
        self.number = number
        self.record = record
        self.fields = record.fields_by_name

    @cached_property
    def owners(self) -> dict[str, str]:
        """The list field of each record that lists this one, by the name of that record."""
        return self.file.owners.get(self.record.name, {})

    @cached_property
    def is_added_by_people(self) -> bool:
        return "add" in self.file.manifest.list_record_actions(self.record)

    def list_refusals(self) -> Iterator[Refusal]:
        record = self.record
        yield from self.check_name()
        yield from MetricsCheck(self, record, "record").list_refusals()
        if record.url:
            yield from self.check_url()
        yield from self.check_pages()
        for index, field in enumerate(record.fields):
            yield from FieldCheck(self, f"fields.{index}", field, record).list_refusals()
        yield from self.check_key_of_title()
        yield from self.check_columns()

    def check_name(self) -> Iterator[Refusal]:
        name, app_name = self.record.name, self.file.manifest.name
        subject_type = snake_name(name)
        # Only within the file: another app can have a record of the same name.
        if self.file.record_numbers[subject_type] != self.number:
            yield self.refuse(
                "name",
                f"The record name '{name}' is taken by another record of this "
                f"file. A file has one record of each name, because '{subject_type}' is "
                "the type of its runs and the name of its table. Give this record "
                "another name.",
            )
        table = f"{app_name}_{subject_type}"
        # A table belongs to the app with the longest name that starts it.
        for other in self.installation.app_names:
            if len(other) > len(app_name) and table.startswith(f"{other}_"):
                yield self.refuse(
                    "name",
                    f"The record '{name}' makes the table "
                    f"'{table}', and each table that starts with "
                    f"'{other}_' belongs to the App file '{other}'. "
                    "Give this record another name.",
                )
        if table in self.installation.python_tables:
            yield self.refuse(
                "name",
                f"The record '{name}' makes the table '{table}', and Druks or a "
                "Python app has a table with that name. Give this record another name.",
            )
        for made_name in (table, self.record.link_column):
            if len(made_name) > constants.LONGEST_NAME:
                yield self.refuse(
                    "name",
                    f"The record '{name}' makes the name '{made_name}' in the database, "
                    f"and Postgres keeps only {constants.LONGEST_NAME} characters of a name. Give "
                    "the record a shorter name.",
                )
        if subject_type in RESERVED_SEGMENTS:
            yield self.refuse(
                "name",
                f"A record cannot take the name '{name}'. Druks keeps that "
                "name for its own routes of each app. Give the record another name.",
            )
        if name in self.installation.secret_fields:
            yield self.refuse(
                "name",
                f"A record cannot take the name '{name}'. It is the name of a "
                "service. Give the record another name.",
            )

    def check_url(self) -> Iterator[Refusal]:
        url = self.record.url
        yield from PlainFieldTemplateCheck(self, "url", url, "record", self.fields).list_refusals()
        # Only the text before the first expression is known before a row fills the template.
        start = url.partition("{")[0]
        if start and not ABSOLUTE_URL.match(start):
            yield self.refuse(
                "url",
                f"'{start}' starts no web address. Start 'url' with http:// or https://.",
            )

    def check_pages(self) -> Iterator[Refusal]:
        record = self.record
        records_with_pages = self.file.manifest.records_with_pages
        for option, value in (("url", record.url), ("metrics", record.metrics)):
            if value and record.name not in records_with_pages:
                yield self.refuse(
                    option,
                    f"A row of '{record.name}' has no page, and only the page of a row "
                    f"shows '{option}'. Remove '{option}', or give the record a workflow "
                    "or an editable field.",
                )
        # The page of a row shows the list of each record that the row lists.
        if record.views and not records_with_pages & {record.name, *self.owners}:
            yield self.refuse(
                "views",
                f"No page reads the 'views' of '{record.name}'. Remove 'views', or give "
                "the record a workflow or an editable field.",
            )

    def check_key_of_title(self) -> Iterator[Refusal]:
        record = self.record
        if not (record.title_field and self.is_added_by_people):
            return
        key = record.key_field
        has_separate_key = key and not key.title and not key.choices
        if not has_separate_key or not key.get_type(self.records).can_be_made_from_title:
            yield self.refuse(
                "fields",
                "Druks makes the key from the title. Give the record a separate "
                "text or slug key without choices.",
            )

    def check_views(self) -> Iterator[Refusal]:
        kinds = [view.kind for view in self.record.views]
        for index, view in enumerate(self.record.views):
            kind = view.kind
            if kind in kinds[:index]:
                yield self.refuse(
                    "views", f"The record has more than one {kind}. Give '{kind}' once."
                )
            # The refusals of a table come after the views of each record, from
            # ``list_table_checks``.
            elif kind != "table":
                yield from ViewCheck.by_key[kind](
                    self, f"views.{index}.{kind}", self.record, getattr(view, kind)
                ).list_refusals()

    def list_table_checks(self) -> list[TableCheck]:
        checks = [
            TableCheck(self, f"views.{index}.table", self.record, view.table)
            for index, view in enumerate(self.record.views)
            if view.table
        ]
        # ``check_views`` refuses a second table.
        return checks[:1]

    def check_columns(self) -> Iterator[Refusal]:
        record = self.record
        names = [column.field for column in record.columns]
        for index, column in enumerate(record.columns):
            yield from self.check_column_options(index, column)
            if column.field in names[:index]:
                yield self.refuse(
                    "columns",
                    f"The column '{column.field}' of '{record.name}' is here twice. Name it once.",
                )
            else:
                yield from self.check_column(column.field)
        key = record.key_field
        has_page = record.name in self.file.manifest.records_with_pages
        # Druks puts a title first when ``columns`` leaves it out, and the title links the row.
        is_linked_by_key = has_page and key and not record.title_field
        if record.columns and is_linked_by_key and key.name not in names:
            yield self.refuse(
                "columns",
                f"The columns of '{record.name}' leave out its key '{key.name}'. The "
                "key links a row of the list to its page. Add the key to 'columns'.",
            )

    def check_column_options(self, index: int, column: spec.Column) -> Iterator[Refusal]:
        name = column.field
        title, key = self.record.title_field, self.record.key_field
        is_key_replaced = title and key and not key.title
        if is_key_replaced and name == key.name:
            for option, value in (("label", column.label), ("description", column.description)):
                if value:
                    yield self.refuse(
                        f"columns.{index}.{option}",
                        f"The list shows the title '{title.name}' in place of the key "
                        f"'{name}'. Remove '{option}' from '{name}'.",
                    )
        elif column.description:
            place = f"columns.{index}.description"
            if name == "status":
                yield self.refuse(
                    place, "Status has its own line. Remove 'description' from 'status'."
                )
            elif name in self.fields and self.fields[name].lists_rows(self.records):
                yield self.refuse(
                    place,
                    f"'{name}' shows one chip for each row. Remove 'description', or "
                    "name one value of the rows as a path.",
                )
            else:
                yield from PlainFieldTemplateCheck(
                    self, place, column.description, "record", self.fields
                ).list_refusals()

    def check_column(self, name: str) -> Iterator[Refusal]:
        record = self.record
        shown = self.fields.get(name)
        if "." in name:
            first, _, last = name.partition(".")
            field, shown = record.find_listed_field(name, self.records)
            if not field:
                yield self.refuse(
                    "columns",
                    f"'{first}' in '{name}' lists no rows. Start with a 'many' field "
                    "of a record type.",
                )
                return
            if not shown or not shown.holds_one_plain_value:
                yield self.refuse(
                    "columns",
                    f"'{last}' in '{name}' gives no single value. End at a field of "
                    f"'{field.type}' that holds one text, number, true or false, or time.",
                )
                return
        elif name != "status" and not shown:
            yield self.refuse(
                "columns",
                f"The column '{name}' of '{record.name}' is no field of the record. Name "
                "a field of the record, or 'status'.",
            )
        if shown and shown.get_type(self.records).is_document:
            yield self.refuse(
                "columns",
                f"The column '{name}' of '{record.name}' is a markdown field, and a cell "
                "of a list holds one line. Remove the column, or give the field the type "
                "'text'.",
            )

    def check_guest_field(self) -> Iterator[Refusal]:
        record = self.record
        if record.guest_field and not self.is_added_by_people:
            yield self.refuse(
                "fields",
                f"Nothing fills the guest field '{record.guest_field.name}'. Druks "
                f"fills it when a guest adds a row, and nobody adds a row of "
                f"'{record.name}': a person adds rows only to a record that a workflow "
                "works on and that has no 'saves'. Give the record such a workflow, "
                "or remove the field.",
            )

    def check_keyless_lists(self) -> Iterator[Refusal]:
        record, subjects = self.record, self.file.manifest.subjects
        for index, field in enumerate(record.fields):
            if not field.lists_rows(self.records) or self.records[field.type].key_field:
                continue
            place = f"fields.{index}"
            listed_record = self.records[field.type]
            loss = (
                f"The record '{listed_record.name}' has no key, so an answer named "
                f"'{field.name}' replaces all its rows."
            )
            fix = f"Give '{listed_record.name}' a field with 'key: true'."
            if (record.name, field.name) in self.file.answers:
                if listed_record.name in subjects:
                    yield self.refuse(
                        place,
                        f"{loss} A workflow works on '{listed_record.name}', so a person adds "
                        f"rows that the answer deletes. {fix}",
                    )
                for listed_field in listed_record.fields:
                    if listed_field.editable:
                        yield self.refuse(
                            place,
                            f"{loss} A person edits the field '{listed_field.name}', and the "
                            f"answer deletes the edit. {fix}",
                        )
            elif listed_record.name not in subjects and not listed_record.saves:
                yield self.refuse(
                    place,
                    f"Nothing writes the record '{listed_record.name}'. No workflow works on "
                    f"it, and no step of a workflow on '{record.name}' gives an output "
                    f"named '{field.name}'. Add that output to a step, or remove the "
                    "field.",
                )


class SavesCheck(Check):
    def __init__(self, record_check: RecordCheck) -> None:
        super().__init__(record_check, "saves")
        self.record = record_check.record
        self.fields = record_check.fields
        self.saves = self.record.saves
        # ``saves.in`` names a list as ``<owner>.<list>``.
        self.owners_by_list = {
            f"{owner}.{field}": self.records[owner] for owner, field in record_check.owners.items()
        }
        self.owner = self.owners_by_list.get(self.saves.list_name)
        self.owner_key = self.owner.key_field if self.owner else None

    def list_refusals(self) -> Iterator[Refusal]:
        record = self.record
        yield from self.check_owner()
        yield from OnEventCheck(self, "onEvent", self.saves.on_event).list_refusals()
        key = record.key_field
        if not key:
            yield self.refuse(
                "",
                f"The record '{record.name}' has 'saves' and no key. Druks finds the "
                "row of an event by its key, to update the row or to add it. Give "
                f"'{record.name}' a field with 'key: true'.",
            )
        else:
            if key.editable:
                yield self.refuse(
                    "",
                    f"The record '{record.name}' has 'saves', and a person edits its key "
                    f"'{key.name}'. The next event with the old key then adds a second "
                    f"row. Remove 'editable' from '{key.name}'.",
                )
            for name, save in self.saves.on_event.items():
                yield from self.check_person(name)
                if name in self.installation.events:
                    yield from self.check_written_fields(name, save)
                    yield from self.check_lookup(name, save)
                    yield from self.check_key(name, save, key)
        if record.holds_a_sign_in(self.records):
            yield self.refuse(
                "",
                f"The record '{record.name}' has 'saves', and its rows hold a sign-in. "
                "A row with a sign-in belongs to the person who signed in, and an event "
                "cannot give it that person yet. Remove 'saves', or remove the field "
                "typed with a service.",
            )

    def check_owner(self) -> Iterator[Refusal]:
        name, list_name = self.record.name, self.saves.list_name
        first_list = next(iter(self.owners_by_list), None)
        if self.owner:
            if not self.owner_key:
                yield self.refuse(
                    "in",
                    f"The record '{self.owner.name}' has no key. Give '{self.owner.name}' a "
                    "field with 'key: true' so the event can name one row.",
                )
        elif first_list and list_name:
            yield self.refuse(
                "in", f"'{list_name}' does not list '{name}'. Use 'in: {first_list}'."
            )
        elif first_list:
            yield self.refuse(
                "",
                f"The record '{name}' has 'saves' without 'in'. "
                f"Use 'in: {first_list}' to name the list that takes the row.",
            )
        elif list_name:
            yield self.refuse("in", f"No 'many' field lists '{name}'. Remove 'in'.")

    def check_person(self, name: str) -> Iterator[Refusal]:
        record = self.record
        watcher = self.installation.sign_in_events.get(name)
        users = [field.name for field in record.list_fields_of("user")]
        if watcher and not users:
            yield self.refuse(
                f"onEvent.{name}",
                f"The record '{record.name}' has 'saves' on '{name}', the event "
                f"of the watcher '{watcher.name}' on each sign-in to "
                f"'{watcher.watches}', and no field typed 'user'. Druks writes the "
                "person who signed in to such a field. Add a field typed 'user' "
                f"to '{record.name}', or remove the event from 'saves'.",
            )
        elif watcher and len(users) > 1:
            yield self.refuse(
                f"onEvent.{name}",
                f"The record '{record.name}' has 'saves' on '{name}', the event "
                f"of the watcher '{watcher.name}' on each sign-in to "
                f"'{watcher.watches}', and {len(users)} fields typed 'user': "
                f"{', '.join(users)}. Druks writes the person who signed in to one "
                "field, and it cannot tell which. Keep one field typed 'user', or "
                "remove the event from 'saves'.",
            )

    def check_written_fields(self, name: str, save: spec.EventSave) -> Iterator[Refusal]:
        for field_name in save.fields:
            field = self.fields.get(field_name)
            place = f"onEvent.{name}.fields.{field_name}"
            if not field:
                yield self.refuse(
                    f"onEvent.{name}.fields",
                    f"The record '{self.record.name}' has no field '{field_name}'. "
                    "Name a field of the record.",
                )
            elif field.type == "approval":
                yield self.refuse(
                    place,
                    f"An event cannot write the approval '{field_name}'. Remove the mapping.",
                )
            elif field.is_counted:
                yield from self.check_stored_field(self.record, field_name, place)
            elif not field.takes_event_value(self.records):
                yield self.refuse(
                    place,
                    f"An event cannot write the field '{field_name}' of type "
                    f"'{field.type}'. Remove the line from 'fields'.",
                )

    def check_lookup(self, name: str, save: spec.EventSave) -> Iterator[Refusal]:
        place = f"onEvent.{name}"
        owner, owner_key = self.owner, self.owner_key
        if save.lookup and not self.saves.list_name:
            yield self.refuse(f"{place}.lookup", "'lookup' needs 'saves.in'. Remove 'lookup'.")
        elif owner_key and save.lookup:
            [lookup] = save.lookup
            owner_name, _, field_name = lookup.partition(".")
            field = owner.fields_by_name.get(field_name) if owner_name == owner.name else None
            if not field:
                yield self.refuse(
                    f"{place}.lookup",
                    f"'lookup' names '{lookup}', and that is no field of "
                    f"'{owner.name}'. Name a field as '{owner.name}.<field>', such as "
                    f"'{owner.name}.{owner_key.name}'.",
                )
            elif not field.key and not field.holds_one("text"):
                yield self.refuse(
                    f"{place}.lookup",
                    f"'lookup' names '{lookup}', and '{field_name}' is no key and no "
                    "'text' field without 'many'. Druks finds the owner row by one "
                    f"of them. Use '{owner.name}.{owner_key.name}' or such a field in "
                    "'lookup'.",
                )
        elif owner_key and owner_key.name not in self.installation.events[name]:
            yield self.refuse(
                place,
                f"The event '{name}' has no field '{owner_key.name}'. Use 'lookup' "
                f"to give the key '{owner.name}.{owner_key.name}' of the owner row.",
            )

    def check_key(self, name: str, save: spec.EventSave, key: spec.Field) -> Iterator[Refusal]:
        if key.name in save.fields:
            return
        if not key.get_type(self.records).is_filled_by_name:
            yield self.refuse(
                f"onEvent.{name}",
                f"The key '{key.name}' has the type 'agent', and an event gives an "
                "agent only through a line of 'fields'. Give the key a line in "
                "'fields'.",
            )
        elif key.name not in self.installation.events[name]:
            yield self.refuse(
                f"onEvent.{name}",
                f"The event '{name}' has no field with the name of the key of "
                f"the record '{self.record.name}', so it finds no row to save. "
                f"Give '{key.name}' a template in 'fields'.",
            )
