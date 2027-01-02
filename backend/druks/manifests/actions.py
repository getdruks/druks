"""The actions that Druks makes for the records and the workflows of an App file, and
for each Workflow file. Each action is a route and a tool for agents. The actions of an
App file are under ``/api/apps/<app>/actions``, and the start of a Workflow file is under
``/api/workflows``."""

import json
import sys
from collections.abc import Callable
from functools import lru_cache, wraps
from typing import Annotated, ClassVar

import pydantic
from fastapi import APIRouter, Body, Depends, HTTPException, Query, status
from githubkit.exception import RequestError, RequestFailed
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.routing import BaseRoute
from starlette.types import Receive, Scope, Send

from druks import registry
from druks.accounts.enums import AccountKind
from druks.accounts.models import Account
from druks.api.dependencies import SessionDep
from druks.api.exceptions import WorkflowUnavailable
from druks.apps import App
from druks.chat.bots.dependencies import get_bot_user
from druks.chat.dependencies import current_conversation
from druks.chat.models import Conversation
from druks.durable.schemas import WorkflowStart
from druks.models import snake_name
from druks.services.constants import NO_SIGN_IN_CLIENT
from druks.services.exceptions import ServiceNotConnectedError
from druks.services.github import Github
from druks.services.github.exceptions import RepositoryNotFoundError
from druks.signals import following_event
from druks.workflows import Workflow

from . import models, python_types, schemas, spec
from .datastructures import BodyEntry
from .exceptions import RowRefusedError
from .starts import Start


def list_guest_operations(manifest: spec.App) -> list[str]:
    """The ids of the operations of ``manifest`` that a guest can use: the actions of
    each record with a guest field, and the start of each workflow on such a record."""
    guest_records = {record.name: record for record in manifest.records if record.guest_field}
    operations = [
        get_record_operation(action, record)
        for record in guest_records.values()
        for action in manifest.list_record_actions(record)
    ]
    for workflow in manifest.workflows:
        if workflow.runs.on_demand and workflow.record in guest_records:
            operations.append(get_start_operation(workflow))
    return operations


def get_routes(app: type[App], manifest: spec.App) -> APIRouter:
    """The actions of the App file of ``app``. A record that a workflow of the file works
    on has an add and a remove. A record with ``saves`` has no add, because only its
    events add rows. A record with an ``editable`` field has an edit. A workflow that
    runs ``onDemand`` has a start. Each record has a list. The actions on a row whose key
    is a sign-in are only for the person who signed in, as ``RecordRow.get_visible_row``
    says.

    With ``saves.in``, an event or a step can add a row to the list of an owner row."""
    router = APIRouter(prefix="/actions")
    for record in manifest.records:
        RecordRoutes(app, manifest, record).declare(router)
    for workflow in manifest.workflows:
        if workflow.runs.on_demand:
            StartRoute(app.get_workflow(workflow.name)).declare(router)
    return router


class StartRouter(APIRouter):
    """The start of each Workflow file that runs ``onDemand``. A Workflow file has no record,
    so only an operator can start it here.

    One router serves every release: a request finds the files of the release that is current
    when it comes, and keeps that release to its end. So the run that it starts is of the file
    that checked its inputs."""

    def __init__(self) -> None:
        super().__init__(prefix="/api")
        self._definitions = None

    def _get_routes_version(self, seen: set[int] | None = None) -> int:
        # FastAPI reads the version of an included router before it reads its routes, and
        # makes its own copies of them again when the version changed.
        definitions = registry.get_definitions()
        if definitions is not self._definitions:
            self.routes[:] = [get_start_route(started) for started, _ in list_workflow_files()]
            for name in definitions.failures:
                self.add_api_route(
                    f"/workflows/{name}/start",
                    refuse_start,
                    methods=["POST"],
                    include_in_schema=False,
                )
            self._definitions = definitions
            self._mark_routes_changed()
        return super()._get_routes_version(seen)

    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        with registry.pin(registry.get_definitions()):
            await super().handle(scope, receive, send)


@lru_cache(maxsize=1024)
def get_start_route(started: type[Workflow]) -> BaseRoute:
    """The start of the workflow of a Workflow file. Releases with the same file share it."""
    router = APIRouter(prefix="/api")
    StartRoute(started).declare(router)
    return router.routes[0]


async def refuse_start() -> None:
    """The start of a Workflow file that this build of Druks cannot make."""
    raise WorkflowUnavailable


def list_workflow_files() -> list[tuple[type[Workflow], spec.Workflow]]:
    """Each Workflow file that runs ``onDemand``, with its class, by name. Its start and
    the Workflows page list the same files."""
    files = []
    for started in registry.workflow_registry.all():
        # A class of Python that names no app is in the registry too, and it has no file.
        if started.manifest and started.manifest.runs.on_demand:
            files.append((started, started.manifest))
    return sorted(files, key=lambda file: file[1].name)


def list_add_entries(
    record: spec.Record, manifest: spec.App, records: dict[str, spec.Record]
) -> list[BodyEntry]:
    """The values of the body of the add of ``record``, in the order of the body: its
    title or key, then the inputs of each workflow that runs ``onRecordAdd`` on it, each name
    once. An input named like a field takes the type of the field. An input is required
    when one of these workflows requires it, and its default is the first that the file
    gives. An add makes one row, so it takes no rows of a record."""
    key = record.key_field
    inputs = [
        entry for workflow in manifest.list_add_workflows(record) for entry in workflow.inputs
    ]
    fields = record.fields_by_name
    entries = []
    if field := record.naming_field:
        entries.append(BodyEntry(field.name, field, field.get_label(), field.help, True, None))
    for entry in inputs:
        declaration = fields.get(entry.name, entry)
        is_listed = any(each.name == entry.name for each in entries)
        if is_listed or declaration is key or declaration.lists_rows(records):
            continue
        same_name = [other for other in inputs if other.name == entry.name]
        default = next((other.default for other in same_name if other.has_default), None)
        entries.append(
            BodyEntry(
                name=entry.name,
                declaration=declaration,
                label=entry.label or declaration.get_label(),
                help=entry.help or declaration.help,
                is_required=not all(other.optional for other in same_name),
                default=default,
            )
        )
    return entries


def list_edit_entries(record: spec.Record, records: dict[str, spec.Record]) -> list[BodyEntry]:
    """The values of the body of the edit of ``record``: its ``editable`` fields, in the
    order of the file. Only a key is required. The rows that a ``many`` field lists are
    rows of their own, so the edit of the row that lists them does not write them."""
    return [
        BodyEntry(field.name, field, field.get_label(), field.help, field.key, None)
        for field in record.fields
        if field.editable and not field.lists_rows(records)
    ]


def list_start_entries(
    workflow: spec.AppWorkflow | spec.Workflow, records: dict[str, spec.Record]
) -> list[BodyEntry]:
    """The values of the body of the start of ``workflow``: its inputs, in the order of
    the file. An input that the call leaves out takes its ``default``. An input named
    like a field of the record is never required and takes no default, because the row
    has that field."""
    fields = records[workflow.record].fields_by_name if workflow.record else {}
    declarations = workflow.list_input_declarations(records)
    entries = []
    for entry in workflow.inputs:
        declaration = declarations[entry.name]
        is_field = entry.name in fields
        entries.append(
            BodyEntry(
                name=entry.name,
                declaration=declaration,
                label=entry.label or declaration.get_label(),
                help=entry.help or declaration.help,
                is_required=not (entry.optional or is_field),
                default=None if is_field else entry.default,
            )
        )
    return entries


def get_record_operation(action: str, record: spec.Record) -> str:
    """The id of the operation ``action`` (add, edit, remove or list) of ``record``."""
    return f"{action}_{snake_name(record.name)}"


def get_start_operation(workflow: spec.AppWorkflow | spec.Workflow) -> str:
    """The id of the operation that starts ``workflow``."""
    # A Workflow file has hyphens in its name, and the name of a tool has none.
    return f"start_{workflow.name.replace('-', '_')}"


class ActionBody:
    """The body of an add or of a start: one value for each of ``entries``. ``model`` is
    what FastAPI reads the call with, and ``declarations`` gives the part that types each
    value. The two checks turn a value that only a person gives into the value that Druks
    keeps."""

    base: ClassVar[type[pydantic.BaseModel]] = schemas.ManifestInput

    def __init__(
        self, name: str, entries: list[BodyEntry], records: dict[str, spec.Record]
    ) -> None:
        self.records = records
        self.declarations = {entry.name: entry.declaration for entry in entries}
        self.model = python_types.create_model(
            name, {entry.name: self.get_field(entry) for entry in entries}, self.base
        )

    @property
    def parameter(self):
        """What FastAPI reads the body from. A tool call with no arguments sends no body, so
        a body that requires no value can be absent."""
        if any(field.is_required() for field in self.model.model_fields.values()):
            return Body()
        return Body(default_factory=self.model)

    def get_type(self, entry: BodyEntry):
        """The type of ``entry``. A value that the body may leave out takes an empty text as
        no value, because a form sends an empty text for a value that the person left
        empty."""
        python_type = python_types.value_type(entry.declaration, self.records)
        if entry.is_required:
            return python_type

        def read_empty_text_as_none(value):
            if value == "":
                return None
            return value

        return Annotated[python_type | None, pydantic.BeforeValidator(read_empty_text_as_none)]

    def get_field(self, entry: BodyEntry) -> tuple:
        """The type and the default of ``entry``. A value that the call leaves out takes its
        ``default``, also when the value is required: the default gives it."""
        python_type = self.get_type(entry)
        default = ...
        # A default of 0 or false is a default.
        # ast-grep-ignore: rule-2
        if not entry.is_required or entry.default is not None:
            # Pydantic does not convert a default, and the file gives a time as a text.
            default = pydantic.TypeAdapter(python_type).validate_json(json.dumps(entry.default))
        if entry.help:
            python_type = Annotated[python_type, pydantic.Field(description=entry.help)]
        return python_type, default

    async def check_repositories(self, values: dict) -> dict:
        """``values`` with each repository that it gives as GitHub names it. GitHub answers
        the name in its own case, and the new name of a renamed repository, so a row keeps
        the name that the events of GitHub carry. A repository that GitHub does not find is a
        422, and each other answer of GitHub is a 502, so the action writes nothing and
        starts nothing."""
        checked = dict(values)
        for name, declaration in self.declarations.items():
            # The edit leaves out the fields that it does not change, and null empties one.
            if declaration.type != "repository" or not values.get(name):
                continue
            full_names = []
            for repo in declaration.list_items(values[name]):
                try:
                    full_names.append((await Github.get_repository(repo))["full_name"])
                except RepositoryNotFoundError as error:
                    raise RowRefusedError(str(error)) from error
                except RequestFailed as error:
                    raise HTTPException(
                        status.HTTP_502_BAD_GATEWAY,
                        f"GitHub answered the read of the repository '{repo}' with the status "
                        f"{error.response.status_code}. Try again later.",
                    ) from error
                except RequestError as error:
                    raise HTTPException(
                        status.HTTP_502_BAD_GATEWAY,
                        f"GitHub did not answer the read of the repository '{repo}'. Try again "
                        "later.",
                    ) from error
            checked[name] = full_names if declaration.many else full_names[0]
        return checked

    async def check_sign_ins(self, session: AsyncSession, values: dict) -> dict:
        """``values`` with the id of a sign-in in place of each value typed with a service. A
        person gives the login of one of their own sign-ins, so nobody names the sign-in of
        another person. Raises ``RowRefusedError``, which lists the sign-ins of the caller,
        for a value that names none."""
        checked = dict(values)
        for name, declaration in self.declarations.items():
            service = declaration.find_sign_in_service()
            # The edit leaves out the fields that it does not change.
            if not (service and values.get(name)):
                continue
            if not await service.has_sign_in(session):
                raise ServiceNotConnectedError(
                    service.slug, NO_SIGN_IN_CLIENT.format(title=service.title)
                )
            account = await Account.get_current(session)
            connections = await service.list_for_account(account)
            given = values[name].casefold()
            matched = [each for each in connections if each.login.casefold() == given]
            if not matched:
                logins = ", ".join(each.login for each in connections if each.login)
                raise RowRefusedError(
                    f"You have no sign-in to {service.slug} as '{values[name]}'. Connect it in "
                    f"Settings, or give one of your sign-ins: {logins or 'none'}."
                )
            checked[name] = matched[0].id
        return checked


class EditBody(ActionBody):
    """The body of an edit. Each value is optional, also the key: a field that the call
    leaves out keeps its value. The body gives no ``help`` of a field."""

    base = schemas.Edit

    def get_field(self, entry: BodyEntry) -> tuple:
        return self.get_type(entry), None


class ActionRoutes:
    """What the routes of a record and the route of a start share. ``record`` is the record
    of the rows that they act on, and the start of a workflow with no record has none."""

    def __init__(self, record: spec.Record | None) -> None:
        self.record = record

    async def get_guest(
        self, session: SessionDep, conversation: Conversation | None = Depends(current_conversation)
    ) -> str | None:
        """The guest who calls, or None for an operator. Each other account needs a
        conversation and a record that guests can use."""
        account = await Account.get_current(session)
        if account and account.kind != AccountKind.OPERATOR:
            # A number's admin can also see conversations of the number's account.
            if conversation and conversation.account_id != account.id:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation not found.")
            user = await get_bot_user(conversation)
            if not self.record or not self.record.guest_field:
                raise HTTPException(
                    status.HTTP_403_FORBIDDEN,
                    "Guests cannot use this action. Ask a team member for help.",
                )
            return user.phone or user.id

    def add_route(
        self,
        router: APIRouter,
        endpoint: Callable,
        *,
        method: str,
        path: str,
        operation: str,
        description: str,
        status_code: int | None = None,
    ) -> None:
        """Add ``endpoint`` to ``router``. ``description`` is the text of the tool. Each action
        enters a router here, so each one answers a refusal of a row with the status and the
        detail of the refusal."""

        # FastAPI reads the parameters and the answer of ``endpoint`` through the wrapper.
        @wraps(endpoint)
        async def answer(*args, **kwargs):
            try:
                return await endpoint(*args, **kwargs)
            except RowRefusedError as error:
                raise HTTPException(error.status_code, error.detail) from error

        answer.__doc__ = description
        router.add_api_route(
            path,
            answer,
            methods=[method],
            status_code=status_code,
            operation_id=operation,
            tags=["agent"],
        )


class RecordRoutes(ActionRoutes):
    """The routes that add, edit, remove and list the rows of ``record``, a record of the App
    file ``manifest`` of ``app``. ``model`` is the class of its rows, which checks and writes
    them. A change of a row starts what ``Start.list_for_change`` lists, and the answer names
    each run that started, and each workflow that did not start with its row and its empty
    needs. The change and the runs are one transaction."""

    def __init__(self, app: type[App], manifest: spec.App, record: spec.Record) -> None:
        super().__init__(record)
        self.app = app
        self.manifest = manifest
        self.model: type[models.RecordRow] = getattr(
            sys.modules[f"{app.package}.manifest"], record.name
        )
        self.path = f"/records/{snake_name(record.name)}"

    def declare(self, router: APIRouter) -> None:
        """Add to ``router`` the routes that the record has, as ``App.list_record_actions``
        lists them."""
        declare = {
            "add": self.declare_add,
            "edit": self.declare_edit,
            "remove": self.declare_remove,
            "list": self.declare_list,
        }
        for action in self.manifest.list_record_actions(self.record):
            declare[action](router)

    def get_description(self, text: str) -> str:
        return " ".join(filter(None, [text, self.record.description]))

    def declare_add(self, router: APIRouter) -> None:
        """The add takes the title or the key, and the inputs of each workflow that runs
        ``onRecordAdd``. An input is required when one of these workflows requires it."""
        records = self.manifest.records_by_name
        body = ActionBody(
            get_record_operation("add", self.record),
            list_add_entries(self.record, self.manifest, records),
            records,
        )

        async def add(
            values: body.model,
            session: SessionDep,
            guest: str | None = Depends(self.get_guest),
        ) -> dict:
            return await self.add(session, body, values.model_dump(), guest)

        description = self.get_description(f"Add a {self.record.name}.")
        if workflows := self.manifest.list_add_workflows(self.record):
            names = ", ".join(workflow.name for workflow in workflows)
            description += f" The add starts: {names}."
        self.add_route(
            router,
            add,
            method="POST",
            path=f"{self.path}/add",
            operation=get_record_operation("add", self.record),
            description=description,
            status_code=status.HTTP_201_CREATED,
        )

    async def add(
        self, session: AsyncSession, body: ActionBody, values: dict, guest: str | None
    ) -> dict:
        """Add a row. An input that is no field goes to the runs and is not kept.

        The add starts one run of each workflow that runs ``onRecordAdd`` on the new row, in
        the order of the file, with the inputs that the workflow declares. A new row that
        joins the list of a row changes that row, and the add then starts the workflows that
        the change starts, but none on the new row. A workflow with an empty ``needs`` gets no
        run, and the add does not fail."""
        checked = await body.check_repositories(values)
        given = await body.check_sign_ins(session, checked)
        given = await models.check_granted_accounts(body.declarations.values(), given)
        title_field = self.record.title_field
        if title_field:
            given[self.record.key_field.name] = self.model.make_key(given[title_field.name])
        row = await self.model.add_row(session, given, guest)
        started = []
        not_started = []
        for workflow in self.manifest.list_add_workflows(self.record):
            # A workflow reads only its own inputs in the body.
            start = Start(self.app.get_workflow(workflow.name), row, inputs=given)
            await start.check(session, guest=guest)
            if start.needs:
                not_started.append(start.as_answer())
                continue
            if start.is_refused:
                raise RowRefusedError(start.reason)
            with following_event():
                await start.run()
            started.append(start.as_answer())
        listeners = await self.start_listeners(
            session, row.get_owner_changes(), guest, new_row=(self.record.name, row.id)
        )
        return {
            "id": row.id,
            "key": given[self.record.key_field.name] if title_field else row.key,
            "message": f"**{row.key}** added.",
            "started": started + listeners["started"],
            "not_started": not_started + listeners["not_started"],
        }

    def declare_edit(self, router: APIRouter) -> None:
        """The edit takes the ``editable`` fields of the record, as ``list_edit_entries``
        lists them."""
        records = self.manifest.records_by_name
        body = EditBody(
            get_record_operation("edit", self.record),
            list_edit_entries(self.record, records),
            records,
        )

        async def edit(
            row_id: int,
            values: body.model,
            session: SessionDep,
            guest: str | None = Depends(self.get_guest),
        ) -> dict:
            given = values.model_dump(exclude_unset=True)
            return await self.edit(session, body, row_id, given, guest)

        self.add_route(
            router,
            edit,
            method="PATCH",
            path=f"{self.path}/{{row_id}}/edit",
            operation=get_record_operation("edit", self.record),
            description=self.get_description(f"Edit a {self.record.name}."),
        )

    async def edit(
        self, session: AsyncSession, body: EditBody, row_id: int, values: dict, guest: str | None
    ) -> dict:
        """Edit a row. A field that the call leaves out keeps its value, and a field given as
        null or as an empty text becomes empty. A key cannot be empty. The edit writes only
        the fields whose value differs."""
        existing = await self.model.get_visible_row(session, row_id, guest)
        checked = await body.check_repositories(values)
        given = await body.check_sign_ins(session, checked)
        async with self.model.refuse_a_taken_key(session, given, guest, existing):
            changed = await self.model.update_row(session, row_id, given, guest)
        # update_row uses an UPDATE statement, so the loaded row can still have the old key.
        await session.refresh(existing)
        listeners = await self.start_listeners(session, changed, guest)
        return {"id": row_id, "message": f"**{existing.key}** saved.", **listeners}

    def declare_remove(self, router: APIRouter) -> None:
        async def remove(
            row_id: int, session: SessionDep, guest: str | None = Depends(self.get_guest)
        ) -> dict:
            return await self.remove(session, row_id, guest)

        self.add_route(
            router,
            remove,
            method="DELETE",
            path=f"{self.path}/{{row_id}}",
            operation=get_record_operation("remove", self.record),
            description=self.get_description(f"Remove a {self.record.name}."),
        )

    async def remove(self, session: AsyncSession, row_id: int, guest: str | None) -> dict:
        """Remove a row. Postgres also deletes the rows that the row lists, and empties each
        link to the row. The live runs of each row that goes stop first, as
        ``RecordRow.remove_rows`` says.

        A removed row that a row lists changes that row. A row that Postgres deletes or
        empties changes nothing."""
        row = await self.model.get_visible_row(session, row_id, guest)
        changed = row.get_owner_changes()
        await self.model.remove_rows(session, [row])
        listeners = await self.start_listeners(session, changed, guest)
        return {"message": f"**{row.key}** removed.", **listeners}

    def declare_list(self, router: APIRouter) -> None:
        """The list takes ``limit`` and ``before``. A record with a key field takes ``key``,
        for the rows with that key, and ``search``, for the rows whose key holds a text. The
        key of a listed record is unique only among the rows of one owner row, so a key can
        give more than one row.

        A row whose key is a sign-in is only for the person who signed in, so the list gives
        only the rows of the caller, and nothing tells that another row exists. It takes no
        ``key`` and no ``search``: a person has one row for each sign-in."""
        records = self.manifest.records_by_name
        key = self.record.key_field
        query_model = schemas.ListQuery
        if key and not self.record.holds_a_sign_in(records):
            query_model = pydantic.create_model(
                get_record_operation("list", self.record),
                __base__=schemas.ListQuery,
                key=(
                    python_types.value_type(key, records) | None,
                    pydantic.Field(None, description="Only the rows with this key."),
                ),
                search=(
                    str | None,
                    pydantic.Field(
                        None,
                        description="Only the rows whose key holds this text, in any case.",
                    ),
                ),
            )

        async def list_rows(
            query: Annotated[query_model, Query()],
            session: SessionDep,
            guest: str | None = Depends(self.get_guest),
        ) -> dict:
            rows, next_cursor = await self.model.list_rows(session, query, guest)
            return {"rows": rows, "next_cursor": next_cursor}

        self.add_route(
            router,
            list_rows,
            method="GET",
            path=self.path,
            operation=get_record_operation("list", self.record),
            description=self.get_description(f"List the rows of {self.record.name}."),
        )

    async def start_listeners(
        self,
        session: AsyncSession,
        changed: models.Changes,
        guest: str | None,
        new_row: tuple[str, int] | None = None,
    ) -> dict[str, list[dict]]:
        """Start a run of each workflow that ``changed`` starts, as ``Start.list_for_change``
        lists them, as the caller. Give what the answer of the action names: each workflow
        that started, with the id of its run, and each one that did not start. The answer to
        ``guest`` names only the rows of the guest."""
        starts = await Start.list_for_change(session, self.app, changed, new_row=new_row)
        with following_event():
            for start in starts:
                if not start.is_refused:
                    await start.run()
        answers = {"started": [], "not_started": []}
        for start in starts:
            if await start.row.is_seen_by_guest(session, guest):
                answers["not_started" if start.is_refused else "started"].append(start.as_answer())
        return answers


class StartRoute(ActionRoutes):
    """The route that starts a run of ``started``, the class of a workflow of a file, on one
    row of its record when it has one. The text of the tool is the ``description`` of a
    Workflow file, and a workflow of an App file has none. The body holds the inputs of the
    workflow, as ``list_start_entries`` lists them."""

    def __init__(self, started: type[Workflow]) -> None:
        self.started = started
        self.workflow = started.manifest
        super().__init__(started.records[self.workflow.record] if self.workflow.record else None)
        self.body = ActionBody(
            f"start_{self.workflow.name}",
            list_start_entries(self.workflow, started.records),
            started.records,
        )

    def declare(self, router: APIRouter) -> None:
        """Add the route to ``router``."""
        name = self.workflow.name
        if self.record:

            async def start(
                row_id: int,
                values: Annotated[self.body.model, self.body.parameter],
                session: SessionDep,
                guest: str | None = Depends(self.get_guest),
            ) -> WorkflowStart:
                row = await self.started.subject.get_visible_row(session, row_id, guest)
                return await self.start(session, values.model_dump(), row, guest)

            path = f"/records/{snake_name(self.record.name)}/{{row_id}}/workflows/{name}/start"
            description = f"Start {name} on a {self.record.name}."
        else:

            async def start(
                values: Annotated[self.body.model, self.body.parameter],
                session: SessionDep,
                guest: str | None = Depends(self.get_guest),
            ) -> WorkflowStart:
                return await self.start(session, values.model_dump(), None, guest)

            path = f"/workflows/{name}/start"
            description = f"Start {name}."

        description = self.workflow.description or description
        if self.workflow.inputs:
            inputs = ", ".join(entry.name for entry in self.workflow.inputs)
            description += f" Inputs: {inputs}."
        self.add_route(
            router,
            start,
            method="POST",
            path=path,
            operation=get_start_operation(self.workflow),
            description=description,
            status_code=status.HTTP_202_ACCEPTED,
        )

    async def start(
        self, session: AsyncSession, values: dict, row: models.RecordRow | None, guest: str | None
    ) -> WorkflowStart:
        """Start a run with the inputs ``values``. The start does not write an input to the
        row: the run does, in its first checkpoint.

        A ``needs`` of the workflow names an input or a field, also through a link, such as
        ``product.profile``. Before the start, Druks reads each one: the input of the call,
        or else the field of the row. When one is empty, the start is a 422 and no run
        starts. Druks gives ``started_at`` and ``since`` to the run, so a start does not
        read them. On a row with a going run of the workflow, the start answers a run that
        waits behind it: the run that waits already when the start gives no input, else a
        new run."""
        start = Start(self.started, row, inputs=values)
        await start.check(session, guest=guest)
        label = self.started.get_label()
        if start.needs:
            edit = None
            if self.workflow.inputs and not guest:
                # The form of the start stays open, so it offers the page of the first need.
                edit = await start.needs[0].get_edit_link(session)
            links = {"edit": edit} if edit else {}
            needed = " and ".join(need.get_label() for need in start.needs)
            raise RowRefusedError(f"“{label}” needs {needed}.", links=links)
        if start.is_refused:
            raise RowRefusedError(start.reason)
        # A start whose inputs are all empty gives no input, so it joins the run that waits.
        # A value of 0 or false is an input.
        # ast-grep-ignore: rule-2
        filled = {name: value for name, value in start.inputs.items() if value is not None}
        checked = await self.body.check_repositories(filled)
        start.inputs = await self.body.check_sign_ins(session, checked)
        run_id = await start.run()
        message = f"“{label}” started"
        if row:
            message += f" for “{row.key}”"
        return WorkflowStart(id=run_id, message=f"{message}.")
