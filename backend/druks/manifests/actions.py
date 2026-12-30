"""Each action here is a route and also a tool for agents."""

import json
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from functools import lru_cache
from typing import Annotated, ClassVar
from zoneinfo import ZoneInfo

import pydantic
from fastapi import APIRouter, Body, Depends, HTTPException, Query, status
from psycopg.errors import UniqueViolation
from sqlalchemy import RowMapping, String, cast, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.routing import BaseRoute
from starlette.types import Receive, Scope, Send

from druks import registry, ui
from druks.accounts.enums import AccountKind
from druks.accounts.models import Account
from druks.api.dependencies import SessionDep
from druks.api.exceptions import WorkflowUnavailable
from druks.apps import App
from druks.chat.bots.dependencies import get_bot_user
from druks.chat.dependencies import current_conversation
from druks.chat.models import Conversation
from druks.durable.exceptions import RunOverlapError
from druks.durable.schemas import WorkflowStart
from druks.models import snake_name
from druks.services.github.exceptions import GitHubUnavailableError
from druks.signals import following_event
from druks.workflows import Workflow

from . import cells, models, python_types, schemas, spec
from .datastructures import BodyEntry, Changes
from .exceptions import KeyTakenError, RowRefusedError
from .starts import Start


def get_routes(app: type[App]) -> APIRouter:
    router = APIRouter(prefix="/actions")
    for record in app.manifest.records:
        RecordRoutes(app, record).declare(router)
    for workflow in app.manifest.workflows:
        if workflow.runs.on_demand:
            StartRoute(app.get_workflow(workflow.name)).declare(router)
    return router


def list_workflow_files() -> list[type[Workflow]]:
    """The class of each Workflow file that runs ``onDemand``, by name."""
    workflows = [
        workflow
        for workflow in registry.workflow_registry.all()
        # A class of Python that names no app is in the registry too, and it has no file.
        if workflow.manifest and workflow.manifest.runs.on_demand
    ]
    return sorted(workflows, key=lambda workflow: workflow.manifest.name)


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
            self.routes[:] = [get_start_route(started) for started in list_workflow_files()]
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


class ActionBody:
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
        if any(field.is_required() for field in self.model.model_fields.values()):
            return Body()
        # A tool call with no arguments sends no body.
        return Body(default_factory=self.model)

    def get_python_type(self, entry: BodyEntry):
        python_type = python_types.value_type(entry.declaration, self.records)
        if entry.is_required:
            return python_type

        # A form sends an empty text for a value that the person left empty.
        def read_empty_text_as_none(value):
            return None if value == "" else value

        return Annotated[python_type | None, pydantic.BeforeValidator(read_empty_text_as_none)]

    def get_field(self, entry: BodyEntry) -> tuple:
        python_type = self.get_python_type(entry)
        default = ...
        # A call can leave out a required value that has a default, because the default gives
        # it. A default of 0 or false is a default.
        # ast-grep-ignore: rule-2
        if not entry.is_required or entry.default is not None:
            # Pydantic does not convert a default, and the file gives a time as a text.
            default = pydantic.TypeAdapter(python_type).validate_json(json.dumps(entry.default))
        if entry.help:
            python_type = Annotated[python_type, pydantic.Field(description=entry.help)]
        return python_type, default

    async def check_given(self, session: AsyncSession, values: dict) -> dict:
        checked = dict(values)
        try:
            for name, declaration in self.declarations.items():
                # The edit leaves out the fields that it does not change, and null empties one.
                if values.get(name):
                    field_type = declaration.get_type(self.records)
                    checked[name] = await field_type.check_given(session, values[name])
        except GitHubUnavailableError as error:
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(error)) from error
        return checked


class EditBody(ActionBody):
    """Each value is optional, also the key: a field that the call leaves out keeps its
    value."""

    base = schemas.Edit

    def get_field(self, entry: BodyEntry) -> tuple:
        return self.get_python_type(entry), None


class ActionRoutes:
    """``record`` is None for the start of a workflow that works on no record."""

    def __init__(self, record: spec.Record | None) -> None:
        self.record = record

    async def require_guest_access(
        self, session: SessionDep, conversation: Conversation | None = Depends(current_conversation)
    ) -> str | None:
        """The guest who calls, or None for an operator."""
        account = await Account.get_current(session)
        if not account or account.kind == AccountKind.OPERATOR:
            return None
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
        # FastAPI reads the docstring of the endpoint as the text of the tool.
        endpoint.__doc__ = description
        router.add_api_route(
            path,
            endpoint,
            methods=[method],
            status_code=status_code,
            operation_id=operation,
            tags=["agent"],
        )


class RecordRoutes(ActionRoutes):
    """A change of a row and the runs that it starts are one transaction."""

    def __init__(self, app: type[App], record: spec.Record) -> None:
        super().__init__(record)
        self.app = app
        self.model = models.RecordRow.get_class(app, record.name)
        self.path = f"/records/{snake_name(record.name)}"

    def declare(self, router: APIRouter) -> None:
        declare = {
            "add": self.declare_add,
            "edit": self.declare_edit,
            "remove": self.declare_remove,
            "list": self.declare_list,
        }
        for action in self.app.manifest.list_record_actions(self.record):
            declare[action](router)

    def get_description(self, text: str) -> str:
        return " ".join(filter(None, [text, self.record.description]))

    def declare_add(self, router: APIRouter) -> None:
        body = ActionBody(
            self.record.get_operation("add"),
            BodyEntry.list_for_add(self.app.manifest, self.record),
            self.app.manifest.records_by_name,
        )

        async def add(
            values: body.model,
            session: SessionDep,
            guest: str | None = Depends(self.require_guest_access),
        ) -> dict:
            return await self.add(session, body, values.model_dump(), guest)

        description = self.get_description(f"Add a {self.record.name}.")
        if workflows := self.app.manifest.list_add_workflows(self.record):
            names = ", ".join(workflow.name for workflow in workflows)
            description += f" The add starts: {names}."
        self.add_route(
            router,
            add,
            method="POST",
            path=f"{self.path}/add",
            operation=self.record.get_operation("add"),
            description=description,
            status_code=status.HTTP_201_CREATED,
        )

    async def add(
        self, session: AsyncSession, body: ActionBody, values: dict, guest: str | None
    ) -> dict:
        given = await body.check_given(session, values)
        title_field = self.record.title_field
        if title_field:
            given[self.record.key_field.name] = self.model.make_key(given[title_field.name])
        values = given | {self.record.guest_field.name: guest} if guest else given
        values = await self.model.check_values(session, values)
        # An input that is no field gives no column. Only the runs get it.
        columns = await self.model.get_columns(session, values, guest)
        async with self.refuse_a_taken_key(session, columns, guest):
            row_id = await self.model.insert_columns(session, columns)
        row = await session.get(self.model, row_id)
        started = []
        not_started = []
        for workflow in self.app.manifest.list_add_workflows(self.record):
            # A workflow reads only its own inputs in the body.
            start = Start(self.app.get_workflow(workflow.name), row, inputs=given)
            await start.check(session, guest=guest)
            if start.needs:
                not_started.append(start.as_answer())
                continue
            if start.is_refused:
                raise RowRefusedError(start.reason)
            # The add starts this run, so its scheduled event names no person.
            with following_event():
                await start.start_run(start.inputs)
            started.append(start.as_answer())
        # The new row changes each row that lists it. No workflow starts on the new row again.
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
        records = self.app.manifest.records_by_name
        body = EditBody(
            self.record.get_operation("edit"),
            BodyEntry.list_for_edit(self.record, records),
            records,
        )

        async def edit(
            row_id: int,
            values: body.model,
            session: SessionDep,
            guest: str | None = Depends(self.require_guest_access),
        ) -> dict:
            given = values.model_dump(exclude_unset=True)
            return await self.edit(session, body, row_id, given, guest)

        self.add_route(
            router,
            edit,
            method="PATCH",
            path=f"{self.path}/{{row_id}}/edit",
            operation=self.record.get_operation("edit"),
            description=self.get_description(f"Edit a {self.record.name}."),
        )

    async def edit(
        self, session: AsyncSession, body: EditBody, row_id: int, values: dict, guest: str | None
    ) -> dict:
        existing = await self.model.get_visible_row(session, row_id, guest)
        given = await body.check_given(session, values)
        async with self.refuse_a_taken_key(session, given, guest, existing):
            changed = await self.model.update_row(session, row_id, given, guest)
        # update_row uses an UPDATE statement, so the loaded row can still have the old key.
        await session.refresh(existing)
        listeners = await self.start_listeners(session, changed, guest)
        return {"id": row_id, "message": f"**{existing.key}** saved.", **listeners}

    def declare_remove(self, router: APIRouter) -> None:
        async def remove(
            row_id: int, session: SessionDep, guest: str | None = Depends(self.require_guest_access)
        ) -> dict:
            return await self.remove(session, row_id, guest)

        self.add_route(
            router,
            remove,
            method="DELETE",
            path=f"{self.path}/{{row_id}}",
            operation=self.record.get_operation("remove"),
            description=self.get_description(f"Remove a {self.record.name}."),
        )

    async def remove(self, session: AsyncSession, row_id: int, guest: str | None) -> dict:
        row = await self.model.get_visible_row(session, row_id, guest)
        # A row that Postgres deletes or empties with this one starts nothing.
        owner_changes = row.get_owner_changes()
        await self.model.remove_rows(session, [row])
        listeners = await self.start_listeners(session, owner_changes, guest)
        return {"message": f"**{row.key}** removed.", **listeners}

    def declare_list(self, router: APIRouter) -> None:
        records = self.app.manifest.records_by_name
        key = self.record.key_field
        query_model = schemas.ListQuery
        # A person has one row for each sign-in, so such a record takes no key and no search.
        if key and not self.record.holds_a_sign_in(records):
            query_model = pydantic.create_model(
                self.record.get_operation("list"),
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
            guest: str | None = Depends(self.require_guest_access),
        ) -> dict:
            return await self.list_rows(session, query, guest)

        self.add_route(
            router,
            list_rows,
            method="GET",
            path=self.path,
            operation=self.record.get_operation("list"),
            description=self.get_description(f"List the rows of {self.record.name}."),
        )

    async def list_rows(
        self, session: AsyncSession, query: schemas.ListQuery, guest: str | None
    ) -> dict:
        key = self.record.key_field
        given = query.model_fields_set
        visible = self.model.select_visible_rows(await Account.get_current(session))
        statement = (
            self.model.select_rows(visible)
            .where(self.model.is_visible_to_guest(visible, guest))
            .order_by(visible.c.id.desc())
            .limit(query.limit + 1)
        )
        if query.before:
            statement = statement.where(visible.c.id < query.before)
        if "key" in given:
            statement = statement.where(visible.c[key.name] == query.key)
        if "search" in given:
            # No B-tree index finds a text inside a key, so a search reads the whole table,
            # about 100 ms on 100,000 rows. A trigram index would need the pg_trgm extension.
            statement = statement.where(
                cast(visible.c[key.name], String).icontains(query.search, autoescape=True)
            )
        rows = (await session.execute(statement)).mappings().all()
        next_cursor = rows[query.limit - 1]["id"] if len(rows) > query.limit else None
        # A page of long texts is too long an answer, so only a query by key gets documents.
        shown_rows = await self._list_shown_rows(
            session, rows[: query.limit], guest, with_documents="key" in given
        )
        return {"rows": shown_rows, "next_cursor": next_cursor}

    async def _list_shown_rows(
        self,
        session: AsyncSession,
        rows: Sequence[RowMapping],
        guest: str | None,
        *,
        with_documents: bool,
    ) -> list[dict]:
        key = self.record.key_field
        owner_links = {owner.name: owner.link_column for owner, _ in self.model.list_owners()}
        links = self.record.list_link_fields(self.model.records)
        # Two links can name one record, so the ids of each record are read together.
        row_ids = {name: [row[column] for row in rows] for name, column in owner_links.items()}
        for link in links:
            row_ids[link.type] = row_ids.get(link.type, []) + [row[link.name] for row in rows]
        keys = {
            name: await self.model.get_model(name).read_keys(session, ids, guest)
            for name, ids in row_ids.items()
        }
        own_keys = {row["id"]: key and str(row[key.name]) for row in rows}
        if self.record.holds_a_sign_in(self.model.records):
            # The key column holds the id of the sign-in, and the row shows its login.
            signed_in = select(self.model).where(self.model.id.in_(own_keys))
            own_keys = {row.id: str(row) for row in await session.scalars(signed_in)}
        shown_fields = [
            field
            for field in self.record.list_column_fields(self.model.records)
            if with_documents or not field.get_type(self.model.records).is_document
        ]
        shown_rows = []
        for row, values in zip(rows, self.model.list_row_fields(rows), strict=True):
            fields = {field.name: values[field.name] for field in shown_fields}
            if key and key.name in fields:
                fields[key.name] = own_keys[row["id"]]
            for link in links:
                linked_id = row[link.name]
                fields[link.name] = None
                if linked_id in keys[link.type]:
                    fields[link.name] = {"id": linked_id, "key": keys[link.type][linked_id]}
            owner = None
            for name, column in owner_links.items():
                if row[column] in keys[name]:
                    owner = {"record": name, "id": row[column], "key": keys[name][row[column]]}
                    break
            shown_rows.append(
                {"id": row["id"], "key": own_keys[row["id"]], "owner": owner, "fields": fields}
            )
        return shown_rows

    @asynccontextmanager
    async def refuse_a_taken_key(
        self,
        session: AsyncSession,
        columns: dict,
        guest: str | None,
        existing: models.RecordRow | None = None,
    ) -> AsyncIterator[None]:
        try:
            # The savepoint keeps the transaction usable after the refusal, so that
            # ``get_key_refusal`` can read the row that has the key.
            async with session.begin_nested():
                yield
        except IntegrityError as error:
            # Only a taken key is for a person to correct.
            if error.orig.sqlstate != UniqueViolation.sqlstate:
                raise
            key = self.record.key_field.name
            if not existing or key in columns:
                raise await self.get_key_refusal(session, columns, guest, existing) from error
            # The key of a listed record is unique only among the rows of one owner row, so a
            # move to the list of another row can find the key there.
            label = self.record.get_label()
            moved = f"The list that the edit moves the {label} to has a {label} with"
            if self.record.title_field:
                # The form shows the title and never the key that Druks made from it.
                raise KeyTakenError(f"{moved} this name. Link another row.") from error
            raise KeyTakenError(
                f"{moved} the key '{existing.read_value(key)}'. Link another row, or give "
                "another key."
            ) from error

    async def get_key_refusal(
        self,
        session: AsyncSession,
        columns: dict,
        guest: str | None,
        existing: models.RecordRow | None,
    ) -> KeyTakenError:
        record = self.record
        label = record.get_label()
        field = record.key_field if existing else record.naming_field
        name = "name" if field.title else field.get_label()
        reason = f"A {label} with this {name} exists. Give another {name}."
        if not self.model.has_page():
            return KeyTakenError(reason, name=field.name)
        account = await Account.get_current(session)
        table = self.model.__table__
        key = record.key_field.name
        query = select(self.model).where(
            self.model.is_visible_to(account),
            self.model.is_visible_to_guest(table, guest),
            table.c[key] == columns[key],
        )
        # The key is unique only in one list, so a row of another list is not the one.
        for owner, _ in self.model.list_owners():
            owner_id = columns.get(owner.link_column)
            if existing and owner.link_column not in columns:
                owner_id = getattr(existing, owner.link_column)
            query = query.where(table.c[owner.link_column] == owner_id)
        links = {}
        if row := await session.scalar(query):
            title = row.get_title(ZoneInfo(Account.get_local_timezone(account)))
            links["link"] = ui.Link(
                f"Open “{title}”", page=row.subject_type, arguments={"row_id": str(row.id)}
            )
        return KeyTakenError(reason, name=field.name, links=links)

    async def start_listeners(
        self,
        session: AsyncSession,
        changed: Changes,
        guest: str | None,
        new_row: tuple[str, int] | None = None,
    ) -> dict[str, list[dict]]:
        starts = await Start.list_for_change(session, self.app, changed, new_row=new_row)
        # The change starts these runs, so their scheduled events name no person.
        with following_event():
            for start in starts:
                if not start.is_refused:
                    await start.start_run(start.inputs)
        visible_starts = [start for start in starts if start.row.is_seen_by_guest(guest)]
        return {
            "started": [start.as_answer() for start in visible_starts if not start.is_refused],
            "not_started": [start.as_answer() for start in visible_starts if start.is_refused],
        }


class StartRoute(ActionRoutes):
    def __init__(self, started: type[Workflow]) -> None:
        self.started = started
        self.workflow = started.manifest
        super().__init__(started.records[self.workflow.record] if self.workflow.record else None)
        self.body = ActionBody(
            f"start_{self.workflow.name}",
            BodyEntry.list_for_start(self.workflow, started.records),
            started.records,
        )

    def declare(self, router: APIRouter) -> None:
        name = self.workflow.name
        if self.record:

            async def start(
                row_id: int,
                values: Annotated[self.body.model, self.body.parameter],
                session: SessionDep,
                guest: str | None = Depends(self.require_guest_access),
            ) -> WorkflowStart:
                row = await self.started.subject.get_visible_row(session, row_id, guest)
                return await self.start(session, values.model_dump(), row, guest)

            path = f"/records/{snake_name(self.record.name)}/{{row_id}}/workflows/{name}/start"
            description = f"Start {name} on a {self.record.name}."
        else:

            async def start(
                values: Annotated[self.body.model, self.body.parameter],
                session: SessionDep,
                guest: str | None = Depends(self.require_guest_access),
            ) -> WorkflowStart:
                return await self.start(session, values.model_dump(), None, guest)

            path = f"/workflows/{name}/start"
            description = f"Start {name}."

        # Only a Workflow file can give a description.
        description = self.workflow.description or description
        if self.workflow.inputs:
            inputs = ", ".join(entry.name for entry in self.workflow.inputs)
            description += f" Inputs: {inputs}."
        self.add_route(
            router,
            start,
            method="POST",
            path=path,
            operation=self.workflow.get_start_operation(),
            description=description,
            status_code=status.HTTP_202_ACCEPTED,
        )

    async def start(
        self, session: AsyncSession, values: dict, row: models.RecordRow | None, guest: str | None
    ) -> WorkflowStart:
        # The start writes no input to the row. The run does, in its first checkpoint.
        start = Start(self.started, row, inputs=values)
        await start.check(session, guest=guest)
        label = self.started.get_label()
        if start.needs:
            edit = None
            if self.workflow.inputs and not guest:
                # The form of the start stays open, so it offers the page of the first need.
                edit = await cells.get_edit_link(session, start.needs[0])
            links = {"edit": edit} if edit else {}
            needed = " and ".join(need.get_label() for need in start.needs)
            raise RowRefusedError(f"“{label}” needs {needed}.", links=links)
        if start.is_refused:
            raise RowRefusedError(start.reason)
        # A start whose inputs are all empty gives no input, so it joins the run that waits.
        # A value of 0 or false is an input.
        # ast-grep-ignore: rule-2
        filled = {name: value for name, value in start.inputs.items() if value is not None}
        inputs = await self.body.check_given(session, filled)
        try:
            run_id = await start.start_run(inputs)
        except RunOverlapError as error:
            raise RowRefusedError(str(error)) from error
        message = f"“{label}” started"
        if row:
            message += f" for “{row.key}”"
        return WorkflowStart(id=run_id, message=f"{message}.")
