import dataclasses
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from druks import models, ui
from druks.accounts.models import Account
from druks.apps import App
from druks.services import Service

from . import schemas, spec
from .cells import Clock, FieldColumn, get_title_line
from .datastructures import BodyEntry
from .field_types import sort_options
from .models import RecordRow


def needs_page(entries: Sequence[BodyEntry], records: dict[str, spec.Record]) -> bool:
    return len(entries) > 10 or any(
        entry.declaration.get_type(records).is_document
        or entry.declaration.list_row_columns(records)
        for entry in entries
    )


class FormFields:
    """A Workflow file has no app and no records. ``options`` collects what the shell needs to
    draw each form of the page, by its operation."""

    def __init__(
        self, session: AsyncSession, account: Account | None, app: type[App] | None = None
    ) -> None:
        self.session = session
        self.account = account
        self.app = app
        self.records: dict[str, spec.Record] = app.manifest.records_by_name if app else {}
        self.clock = Clock(ZoneInfo(Account.get_local_timezone(account)))
        self.options: dict[str, schemas.FormOptions] = {}

    async def list_fields(self, entries: Sequence[BodyEntry]) -> list[ui.Field]:
        return [await self.get_field(entry) for entry in entries]

    async def get_field(self, entry: BodyEntry, link: ui.Link | None = None) -> ui.Field:
        """``link`` opens the page of the row that the ``default`` of ``entry`` names."""
        shared = {
            "name": entry.name,
            "label": entry.label,
            "help_text": entry.get_help_text(),
            "is_required": entry.is_required,
        }
        if columns := entry.list_columns(self.records):
            rows = entry.declaration.list_items(entry.default)
            return ui.RowsField(
                **shared,
                fields=await self.list_fields(columns),
                value=[row for row in rows or [] if row],
                max_rows=entry.declaration.max_items,
                is_many=entry.declaration.many,
            )
        field_type = entry.declaration.get_type(self.records)
        return await field_type.get_form_field(self, entry, shared, link)

    async def load_columns(
        self, model: type[RecordRow], names: Iterable[str], rows: Sequence[RecordRow]
    ) -> dict[str, FieldColumn]:
        fields = model.record.fields_by_name
        columns = {name: FieldColumn(model, fields[name], self.clock) for name in names}
        for column in columns.values():
            await column.load(self.session, rows, self.account)
        return columns

    async def list_row_fields(
        self, entries: Sequence[BodyEntry], columns: dict[str, FieldColumn], row: RecordRow
    ) -> list[ui.Field]:
        """``columns`` must have loaded ``row``."""
        fields = []
        for entry in entries:
            if entry.declaration.lists_rows(self.records):
                field = await self.get_field(entry)
                field.value = await self._list_listed_rows(entry, row, field.fields) or field.value
                fields.append(field)
                continue
            value, link = columns[entry.name].get_form_value(row)
            # Zero and false are values, so only an empty one leaves the default.
            if value not in (None, "", []):
                entry = dataclasses.replace(entry, default=value)
            fields.append(await self.get_field(entry, link))
        return fields

    async def _list_listed_rows(
        self, entry: BodyEntry, row: RecordRow, fields: Sequence[ui.Field]
    ) -> list[dict]:
        listed = row.get_model(entry.declaration.type)
        visible = listed.select_visible_rows(self.account, row)
        statement = select(aliased(listed, visible)).order_by(visible.c.id)
        rows = (await self.session.scalars(statement)).all()
        column_entries = entry.list_columns(self.records)
        names = [column_entry.name for column_entry in column_entries]
        field_columns = await self.load_columns(listed, names, rows)
        table_rows = []
        for listed_row in rows:
            cells = {}
            for column_entry, field in zip(column_entries, fields, strict=True):
                value, _ = field_columns[column_entry.name].get_form_value(listed_row)
                cells[field.name] = await self._get_cell_value(column_entry, field, value)
            table_rows.append(cells)
        return table_rows

    async def _get_cell_value(self, column_entry: BodyEntry, field: ui.Field, value):
        if value in (None, "", []):
            return field.value
        # A select holds the value as it is, and to build one again reads its options again.
        if field.field in ("select", "multi_select"):
            return value
        filled_field = await self.get_field(dataclasses.replace(column_entry, default=value))
        return filled_field.value

    def get_choice_field(
        self, entry: BodyEntry, shared: dict, options: list[ui.Option]
    ) -> ui.Field:
        if entry.declaration.many:
            return ui.MultiSelectField(**shared, options=options, value=entry.default or [])
        return ui.SelectField(**shared, options=options, value=entry.default or "")

    def list_choice_options(self, choices: Sequence[str]) -> list[ui.Option]:
        return [ui.Option(spec.choice_label(choice), value=choice) for choice in choices]

    async def list_row_options(
        self, record: spec.Record, key: str | None, link: ui.Link | None
    ) -> list[ui.Option]:
        model = RecordRow.get_class(self.app, record.name)
        visible = model.select_visible_rows(self.account)
        statement = select(aliased(model, visible)).order_by(visible.c.id)
        rows = (await self.session.scalars(statement)).all()
        titles = {row.id: row.get_title(self.clock.zone) for row in rows}
        title_counts = Counter(titles.values())
        namesakes = [row for row in rows if title_counts[titles[row.id]] > 1]
        namesake_values = await model.get_row_values(
            self.session, namesakes, self.account, record.counted_fields
        )
        options = []
        for row in rows:
            title = titles[row.id]
            row_key = row.key_text()
            if row.id in namesake_values:
                line = await get_title_line(row, namesake_values[row.id], self.clock)
                title = f"{title} · {line or row_key}"
            option = ui.Option(title, value=row_key)
            if row_key == key:
                option.link = link
            options.append(option)
        return sort_options(options)

    def get_input_options(self, entries: Sequence[BodyEntry]) -> dict[str, schemas.InputOptions]:
        options = {}
        for entry in entries:
            declaration = entry.declaration
            options[entry.name] = schemas.InputOptions(
                many=declaration.many,
                max_length=declaration.max_length,
                max_items=declaration.max_items,
                minimum=declaration.minimum,
                maximum=declaration.maximum,
                columns=self.get_input_options(entry.list_columns(self.records)),
                **declaration.get_type(self.records).get_input_options(self),
            )
        return options

    def find_add_link(self, record: spec.Record) -> ui.Link | None:
        pages = {page.route: page for page in self.app.page_routes.all()}
        page = pages.get(f"/{models.snake_name(record.name)}/add")
        if page and record.name in self.app.manifest.navigation_record_names:
            return ui.Link(record.action_label("Add"), page=page.name, icon="plus")

    def get_connect_url(self, service: type[Service]) -> str:
        """It is empty for a Workflow file, which has no such page."""
        return getattr(self.app, service.slug).connect_url if self.app else ""

    def get_install_url(self) -> str:
        """It is empty unless the account is an admin, because only an admin can connect a
        service for everyone."""
        return "/settings/connections" if self.account and self.account.is_admin else ""


class Add:
    """On the page of ``owner``, the new row goes in the list of ``owner``, so the form has no
    field for that link."""

    def __init__(self, app: type[App], record: spec.Record, owner: RecordRow | None = None) -> None:
        self.manifest = app.manifest
        self.record = record
        self.owner = owner
        self.title = f"Add {record.get_label()}"
        self.operation = record.get_operation("add")
        entries = BodyEntry.list_for_add(self.manifest, record)
        self.owner_link = None
        if owner:
            names = {entry.name for entry in entries}
            # ``get_link_columns`` writes the list column from each link in turn, so only the
            # last link decides which list the new row joins.
            for field in record.fields:
                if field.holds_one(owner.record.name) and field.name in names:
                    self.owner_link = field.name
        self.entries = [entry for entry in entries if entry.name != self.owner_link]

    @property
    def previews(self) -> list[dict]:
        names = {entry.name for entry in self.entries}
        return [
            {"service": field.type, "field": field.name, "inputs": field.preview}
            for field in self.record.fields
            if field.preview and field.name in names
        ]

    @property
    def needs_page(self) -> bool:
        # The drawing of each account needs the room beside the form.
        return bool(self.previews) or needs_page(self.entries, self.manifest.records_by_name)

    @property
    def has_form(self) -> bool:
        if "add" not in self.manifest.list_record_actions(self.record):
            return False
        # With no link to the owner, the new row would not join the list on its page.
        if self.owner and not self.owner_link:
            return False
        records = self.manifest.records_by_name
        # A form cannot give rows inside a row.
        return not any(entry.holds_rows_in_a_row(records) for entry in self.entries)

    async def get_action(self, forms: FormFields) -> ui.Action:
        arguments = {}
        if self.owner:
            key = self.owner.read_value(self.owner.record.key_field.name)
            arguments = {self.owner_link: key}
        forms.options[self.operation] = self.get_options(forms)
        return ui.Action(
            label=self.record.action_label("Add"),
            icon="plus",
            operation=self.operation,
            fields=await forms.list_fields(self.entries),
            arguments=arguments,
        )

    def get_options(self, forms: FormFields) -> schemas.FormOptions:
        asking_labels = [
            f"“{workflow.get_label()}”"
            for workflow in self.manifest.list_add_workflows(self.record)
            if any(step.ask for step in workflow.steps)
        ]
        options = schemas.FormOptions(
            kind="add",
            title=self.title,
            singular=self.record.get_label(),
            description=self.record.description or "",
            inputs=forms.get_input_options(self.entries),
            page=self.needs_page,
        )
        if asking_labels:
            options.after = f"Adding it also starts {' and '.join(asking_labels)}."
        if self.owner:
            options.owner = self.owner.get_title(forms.clock.zone)
        return options


class StartForms:
    """``for_chat`` holds each workflow whose start no form can hold, because a form cannot
    give rows inside a row."""

    def __init__(
        self,
        forms: FormFields,
        workflows: Sequence[spec.AppWorkflow],
        row: RecordRow | None = None,
    ) -> None:
        self.forms = forms
        self.row = row
        self.starts: list[tuple[spec.AppWorkflow, list[BodyEntry]]] = []
        self.for_chat: list[spec.AppWorkflow] = []
        for workflow in workflows:
            entries = BodyEntry.list_for_start(workflow, forms.records)
            if any(entry.holds_rows_in_a_row(forms.records) for entry in entries):
                self.for_chat.append(workflow)
            else:
                self.starts.append((workflow, entries))

    async def list_actions(self) -> list[ui.Action]:
        arguments = {}
        if self.row:
            arguments = {"row_id": str(self.row.id)}
        listed = []
        for workflow, entries in self.starts:
            label = workflow.get_label()
            # Only a lone button can read "Start now", which names no workflow.
            if len(self.starts) == 1:
                label = workflow.get_start_label()
            operation = workflow.get_start_operation()
            self.forms.options[operation] = self._get_options(workflow, entries)
            listed.append(
                ui.Action(
                    label=label,
                    operation=operation,
                    arguments=arguments,
                    fields=await self._list_fields(workflow, entries),
                )
            )
        return listed

    async def _list_fields(
        self, workflow: spec.AppWorkflow, entries: Sequence[BodyEntry]
    ) -> list[ui.Field]:
        declared_defaults = {entry.name: entry.default for entry in workflow.inputs}
        field_columns = {}
        if self.row:
            names = [
                entry.name for entry in entries if entry.name in self.row.record.fields_by_name
            ]
            field_columns = await self.forms.load_columns(type(self.row), names, [self.row])
        fields = []
        for entry in entries:
            if entry.name in field_columns:
                # ``list_for_start`` gives such an input no default. The form shows the default
                # of the input when the row has no value.
                entry = dataclasses.replace(entry, default=declared_defaults[entry.name])
                [field] = await self.forms.list_row_fields([entry], field_columns, self.row)
            else:
                field = await self.forms.get_field(entry)
            # A required box must be ticked, and false is a value too.
            if entry.name in workflow.needs and field.field != "checkbox":
                field.is_required = True
            fields.append(field)
        return fields

    def _get_options(
        self, workflow: spec.AppWorkflow, entries: Sequence[BodyEntry]
    ) -> schemas.FormOptions:
        options = schemas.FormOptions(
            kind="start",
            title=workflow.get_label(),
            description=workflow.description or "",
            after=self._get_question_line(workflow),
            inputs=self.forms.get_input_options(entries),
            page=needs_page(entries, self.forms.records),
        )
        if self.row:
            options.owner = self.row.get_title(self.forms.clock.zone)
            for name in options.inputs.keys() & self.row.record.fields_by_name.keys():
                options.inputs[name].from_row = True
        return options

    def _get_question_line(self, workflow: spec.AppWorkflow) -> str:
        ask_step = next((step for step in workflow.steps if step.ask), None)
        if not ask_step:
            return ""
        givers = self.forms.app.get_workflow(workflow.name).givers
        declarations = {giver.name: giver for giver in givers}
        if self.row:
            declarations |= self.row.record.fields_by_name
        labels = [
            declarations[name].get_label() if name in declarations else spec.make_label(name)
            for name in ask_step.ask
        ]
        verb = "to approve" if ask_step.approves else "about"
        return f"You will be asked {verb} the {spec.join_labels(labels)} before it finishes."


class Connections:
    """Call ``read`` first. Then ``links`` go beside the facts of the page, ``notices`` go
    above them, and ``disabled`` says why a start cannot run yet, by its operation."""

    def __init__(
        self,
        forms: FormFields,
        record: spec.Record | None,
        starts: StartForms | None = None,
        *,
        adding: Sequence[BodyEntry] = (),
        on_list: bool = False,
    ) -> None:
        self.forms = forms
        self.record = record
        self.on_list = on_list
        self.links: list[ui.Block] = []
        self.notices: list[ui.Callout] = []
        self.disabled: dict[str, str] = {}
        # One declaration for each type, so the page asks for each service once.
        self.declarations: dict[str | None, spec.Entry] = {}
        self.required_types: set[str | None] = set()
        self.workflows_by_type = defaultdict(list)
        if record:
            self.declarations = {field.type: field for field in record.fields}
            self.required_types = {
                field.type for field in record.fields if field.key or field.preview
            }
        for entry in adding:
            self.declarations.setdefault(entry.declaration.type, entry.declaration)
            if entry.is_required:
                self.required_types.add(entry.declaration.type)
        for workflow, entries in starts.starts if starts else []:
            for entry in entries:
                self.declarations.setdefault(entry.declaration.type, entry.declaration)
                if entry.is_required:
                    self.workflows_by_type[entry.declaration.type].append(workflow)

    async def read(self) -> None:
        for declaration in self.declarations.values():
            if service := declaration.find_sign_in_service():
                await self._read_sign_in(declaration, service)
            elif service := declaration.find_account_service():
                await self._read_install(declaration, service)

    async def _read_sign_in(self, declaration: spec.Entry, service: type[Service]) -> None:
        url = self.forms.get_connect_url(service)
        if not await service.list_for_account(self.forms.account):
            connect = ui.Link(f"Connect {service.title}", url=url)
            self._add_missing(declaration, service, [connect])
        elif not self.record:
            self.links.append(ui.Link(f"Connect a {service.title} sign-in", url=url))
        elif not self.on_list:
            self.links.append(ui.Text(f"{service.title} is connected."))
            self.links.append(ui.Link("Connect another account", url=url))

    async def _read_install(self, declaration: spec.Entry, service: type[Service]) -> None:
        if await service.list_granted_accounts():
            return
        controls = []
        install = f"Ask an admin to connect {service.title}."
        if url := self.forms.get_install_url():
            controls = [ui.Link("Open Connections", url=url)]
            install = f"Install {service.title} in Settings → Connections."
        self._add_missing(declaration, service, controls, install)

    def _add_missing(
        self,
        declaration: spec.Entry,
        service: type[Service],
        controls: list[ui.Link],
        install: str = "",
    ) -> None:
        """``install`` says who connects a service that a person does not sign in to."""
        workflows = self.workflows_by_type[declaration.type]
        label = declaration.get_label()
        if workflows:
            reason = f"“{workflows[0].get_label()}” cannot start until you connect it."
        elif declaration.type in self.required_types:
            reason = f"You cannot choose “{label}” until you connect it."
        else:
            # The page of a row already shows a field of the row as "Not connected".
            is_shown = self.record and declaration.name in self.record.fields_by_name
            if self.on_list or not is_shown:
                self.links.append(ui.Text(f"{label}: Not connected"))
            self.links.extend(controls or [ui.Text(install)])
            return
        for workflow in workflows:
            self.disabled[workflow.get_start_operation()] = "Not connected"
        self.notices.append(
            ui.Callout(
                f"{reason} {install}".strip(),
                title=f"{service.title} is not connected",
                tone="warning",
                controls=controls,
            )
        )
