"""Make the Python classes of a manifest file: its tables, the contracts of its
instructions, its workflows and its service."""

import importlib.util
import logging
import sys
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import datetime
from importlib.machinery import ModuleSpec

import httpx
import pydantic
from blinker import signal
from sqlalchemy import ForeignKey, UniqueConstraint, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, column_property, mapped_column, relationship

from druks import models, registry
from druks.apps import App
from druks.browser import BrowserClient, BrowserSession
from druks.files import File, FileField
from druks.secrets.models import VaultSecret
from druks.services import Connection, Service, auth
from druks.services.base import ScopedService
from druks.services.client import ServiceClient
from druks.services.exceptions import ServiceNotConnectedError
from druks.workflows import Instruction, Workflow

from . import actions, constants, pages, python_types, schemas, spec, steps, watchers
from .check import is_cron
from .contracts import ManifestOutput
from .datastructures import WatchedCard
from .exceptions import ServiceFileError
from .models import Number, RecordRows, Times

logger = logging.getLogger(__name__)


def list_scopes(
    workflows: list[spec.AppWorkflow] | list[spec.Workflow],
    records: list[spec.Record],
    step_files: dict[str, spec.Step],
    watcher_files: list[spec.Watcher],
) -> dict[str, set[str]]:
    """The scopes that a file with ``workflows`` and ``records`` asks for at each service:
    what the ``access`` names of each step, also in the Step file that a step uses, and of
    each Watcher file whose event a workflow or a record of the file takes. A file writes
    the names of the service, and this gives the scopes of the provider."""
    clients = {
        service.slug: service.Authentication.get_client()
        for service in registry.service_registry.declared()
        if service.Authentication.has_sign_in()
    }
    watchers_by_event = {watcher.emits.name: watcher for watcher in watcher_files}
    holders = [
        watchers_by_event[event]
        for record in records
        if record.saves
        for event in record.saves.on_event
        if event in watchers_by_event
    ]
    for workflow in workflows:
        holders += [step_files.get(step.uses, step) for step in workflow.steps] + [
            watchers_by_event[event]
            for event in workflow.runs.on_event
            if event in watchers_by_event
        ]
    asked = defaultdict(set)
    for holder in holders:
        for entry in holder.access:
            slug = entry.partition(".")[0]
            asked[slug].update(clients[slug].get_scopes([entry]))
    return asked


def declare_app(
    manifest: spec.App,
    step_files: dict[str, spec.Step],
    workflow_files: dict[str, spec.Workflow],
    watcher_files: list[spec.Watcher],
) -> None:
    """Make the App class of an App file and register it, with its instructions, its
    tables and its workflows. ``step_files`` and ``workflow_files`` hold the Step files
    and the Workflow files of the installation by name, which a ``uses`` step can name.
    ``watcher_files`` holds the Watcher files of the installation. The app asks for the
    scopes that ``list_scopes`` gives, at each service that types a field or an input,
    that a step with an ``actor`` names in its ``access``, or that a watcher on a sign-in
    polls for a record that saves its event. A person allows the app on their sign-in to
    a service of a step with an ``actor`` or of such a watcher. The record shows the items
    of the sign-in to each person who can use the app.
    The package of the app is the package that ``python`` names, and
    ``App.discover()`` loads its modules. The class keeps the file as ``manifest``. Its
    home page is ``pages.get_home_page``, unless the package declares a page at ``/``, and
    ``pages.discover`` declares the row pages of ``manifest.records_with_pages``.
    ``steps.start_on_event`` receives each event that the ``saves`` of a record names.
    At each start of Druks, ``steps.set_held_timers`` sets the timers of its time fields."""
    package = manifest.python
    if not package:
        # The app has no Python code. Its package is only in memory, so Druks finds no
        # module and no folder under it.
        package = f"druks_manifest_{manifest.name}"
        sys.modules[package] = importlib.util.module_from_spec(
            ModuleSpec(package, None, is_package=True)
        )
    described = manifest.model_dump(include={"name", "icon", "description"}, exclude_none=True)
    user_sign_ins = {
        service for workflow in manifest.workflows for service in spec.list_user_sign_ins(workflow)
    }
    watched = {
        watcher.watches
        for watcher in watcher_files
        for record in manifest.records
        if record.saves and watcher.emits.name in record.saves.on_event
    }
    shared = {
        service.slug
        for service in registry.service_registry.declared()
        if service.slug in watched and service.Authentication.has_sign_in()
    }
    typed = [
        *(field.type for record in manifest.records for field in record.fields),
        *(entry.type for workflow in manifest.workflows for entry in workflow.inputs),
        *user_sign_ins,
        *shared,
    ]
    asked = list_scopes(manifest.workflows, manifest.records, step_files, watcher_files)
    scoped = {
        service.slug: ScopedService(
            service,
            tuple(sorted(asked[service.slug])),
            # The user of a step with an ``actor``, and the person whose sign-in a record
            # saves, choose the app on a sign-in.
            is_allowed_by_person=service.slug in user_sign_ins | shared,
            is_shared=service.slug in shared,
        )
        for service in registry.service_registry.declared()
        if service.slug in typed
    }
    app = type(
        manifest.name,
        (App,),
        {
            **scoped,
            **described,
            "package": package,
            "has_app_file": True,
            "manifest": manifest,
            "_get_action_routes": classmethod(lambda app: actions.get_routes(app, manifest)),
            "_get_home_page": classmethod(lambda app: pages.get_home_page(app, manifest)),
            "get_statuses_for_subjects": classmethod(pages.get_statuses_for_subjects),
            "_list_rows_above_and_below": classmethod(pages.list_rows_above_and_below),
            "discover": classmethod(lambda app: pages.discover(app, manifest)),
            "on_startup": classmethod(steps.set_held_timers),
        },
    )
    instructions = declare_instructions(
        manifest.instructions,
        workflows=manifest.workflows,
        records={record.name: record for record in manifest.records},
        step_files=step_files,
        workflow_files=workflow_files,
    )
    for attribute, instruction in instructions.items():
        instruction.register(app.instructions, f"{app.name}.{attribute}", app=app.name)
        if instruction.browser:
            instruction.browser.register(app.browser_sessions, instruction.id, app=app.name)
    # A workflow class finds its app in the registry.
    registry.app_registry.register(app)
    declare_records(app, manifest)
    declare_workflows(app, manifest, step_files, workflow_files)
    for record in manifest.records:
        if record.saves:
            for name in record.saves.on_event:
                signal(name).connect(steps.start_on_event)


def declare_workflow_file(
    manifest: spec.Workflow,
    step_files: dict[str, spec.Step],
    workflow_files: dict[str, spec.Workflow],
    watcher_files: list[spec.Watcher],
) -> None:
    """Make the workflow and the instructions of a Workflow file, and file them in the
    registries of the installation. They belong to no app. A workflow that takes the event
    of a watcher on a sign-in runs on that sign-in, a ``Connection``. It declares the
    service of the watcher, and a person allows the workflow on their sign-in."""
    instructions = declare_instructions(
        manifest.instructions,
        workflows=[manifest],
        records={},
        step_files=step_files,
        workflow_files=workflow_files,
    )
    for name, instruction in instructions.items():
        instruction.register(registry.instruction_registry, f"{manifest.name}.{name}")
        if instruction.browser:
            instruction.browser.register(
                registry.browser_session_registry, instruction.id, app=manifest.name
            )
    attributes = {"app": None}
    sign_in_services = {
        service.slug: service
        for service in registry.service_registry.declared()
        if service.Authentication.has_sign_in()
    }
    watched = {
        watcher.watches
        for watcher in watcher_files
        if watcher.emits.name in manifest.runs.on_event and watcher.watches in sign_in_services
    }
    if watched:
        asked = list_scopes([manifest], [], step_files, watcher_files)
        # A ``ScopedService`` reads the ``name`` of the class that declares it.
        attributes |= {"subject": Connection, "name": manifest.name}
        attributes |= {
            slug: ScopedService(
                sign_in_services[slug], tuple(sorted(asked[slug])), is_allowed_by_person=True
            )
            for slug in watched
        }
    declare_workflow(
        manifest,
        records={},
        workflows=[],
        instructions={instruction.name: instruction for instruction in manifest.instructions},
        step_files=step_files,
        workflow_files=workflow_files,
        attributes=attributes,
    )


def declare_step_file(manifest: spec.Step) -> None:
    """Make the instruction of a Step file with a ``prompt``, and file it in the registry
    of the installation under the name of the file. It belongs to no app."""
    [instruction] = declare_instructions(
        [manifest], workflows=[], records={}, step_files={}, workflow_files={}
    ).values()
    instruction.register(registry.instruction_registry, manifest.name)
    if instruction.browser:
        instruction.browser.register(
            registry.browser_session_registry, instruction.id, app=manifest.name
        )


def declare_watcher(manifest: spec.Watcher) -> None:
    """Make the ``Workflow`` class of a Watcher file, as ``watchers.declare_body`` says,
    when something takes its event: a ``saves``, an ``onEvent`` or a Python subscriber.
    Else log one line and register only the event. Like the workflow of a Workflow file, it
    belongs to no app, and its kind is the name of the file. Its cron is its ``every``, and
    its tick is its ``dispatch``. The subject of a run is the sign-in that it polls, or the
    card of a service that people do not sign in to. The class keeps the file as
    ``watcher``: ``steps.start_on_event`` reads the ``manifest`` of each workflow."""
    name = manifest.emits.name
    # A call or a poll gives each field any value that becomes JSON, so the fields have no
    # type.
    event = pydantic.create_model(name, **dict.fromkeys(manifest.emits.field_names, (object, None)))
    event.event_label = manifest.emits.label or ""
    # ``steps.take_event`` reads the key and the title of the item of the event here.
    event.emits = manifest.emits
    registry.event_registry[name] = event
    if not watchers.is_taken(name):
        logger.info(
            "Nothing takes the event %s of the watcher %s, so Druks does not run it.",
            name,
            manifest.name,
        )
        return
    service = next(
        each for each in registry.service_registry.declared() if each.slug == manifest.watches
    )
    is_sign_in = service.Authentication.has_sign_in()
    type(
        manifest.name,
        (Workflow,),
        {
            **watchers.declare_body(manifest, service),
            "app": None,
            "kind": manifest.name,
            "subject": Connection if is_sign_in else WatchedCard,
            "watcher": manifest,
            "every": manifest.runs.on_schedule,
            "_tells_a_failure_once": True,
            "_fingerprint": spec.get_fingerprint([manifest]),
        },
    )


class ServiceFileClient(ServiceClient):
    """The client of the service of a Service file. It sends its requests to
    ``https://<host>``, with each secret of the card that names a header alone in that
    header. ``ServiceNotConnectedError`` when the card has no such secret. Its errors show
    no secret as the client sent it: ``get_error_message`` hides each secret that the API
    quotes, and ``stream`` names only the kind of the error of a request that got no
    answer."""

    error = ServiceFileError

    def __init__(self, manifest: spec.Service, card: dict[str, str]) -> None:
        self.name = manifest.name
        self.url = f"https://{manifest.host}"
        self.headers = {}
        for secret in manifest.secrets:
            if secret.header:
                # A card that an admin connected before the file named the secret lacks it.
                if secret.name not in card:
                    raise ServiceNotConnectedError(
                        self.name,
                        f"The card of {self.name} has no '{secret.name}', which its Service "
                        "file names. Paste it on the card in Settings → Connections → "
                        "Services.",
                    )
                self.headers[secret.header] = card[secret.name]

    @asynccontextmanager
    async def stream(self, method: str, path: str, **values) -> AsyncIterator[httpx.Response]:
        async with AsyncExitStack() as opened:
            # Only the request is in the try. An error in the block of the caller is no
            # error of this request, so it stays as it is.
            try:
                response = await opened.enter_async_context(super().stream(method, path, **values))
            except httpx.HTTPError as error:
                raise ServiceFileError(
                    f"Druks could not reach {self.name} for {method} {self.url}{path}: "
                    f"{type(error).__name__}. Check the host of the Service file and the "
                    "secrets of its card."
                ) from None
            yield response

    def get_error_message(self, response: httpx.Response) -> str:
        """What the API answered, with each secret that the client sends hidden."""
        answer = super().get_error_message(response)
        for value in self.headers.values():
            # An API can quote the key of a value such as "Bearer <key>" with no "Bearer".
            for secret in (value, *value.split()[-1:]):
                answer = answer.replace(secret, "<redacted>")
        return answer


def declare_service(manifest: spec.Service) -> None:
    """Make the Service class of a Service file. Its card has one secret field for each
    secret of the file, and one text field for each fact. ``get_client()`` makes a
    ``ServiceFileClient`` from the card. The secrets proxy of a box puts a secret with a
    ``header`` alone in that header, as the client does. The class is in the module
    ``druks_manifest_<name>``, which is only a name, so the check tells it from a service
    that Python defines."""
    secret_headers = {secret.name: secret.header for secret in manifest.secrets}

    class Authentication(auth.Authentication):
        @classmethod
        def get_auth(cls, name: str, row: VaultSecret) -> tuple[str, str]:
            header = secret_headers.get(name.removeprefix(f"{cls.service.slug}_"))
            if header:
                return header, ""
            return super().get_auth(name, row)

    async def get_client(cls) -> ServiceFileClient:
        return ServiceFileClient(manifest, (await cls.get()).secrets)

    settings = pydantic.create_model(
        "Settings",
        **{
            secret.name: (
                pydantic.SecretStr,
                pydantic.Field(title=secret.label, description=secret.help),
            )
            for secret in manifest.secrets
        },
        **{
            fact.name: (str, pydantic.Field(title=fact.label, description=fact.help))
            for fact in manifest.facts
        },
    )
    type(
        manifest.name,
        (Service,),
        {
            "__module__": f"druks_manifest_{manifest.name}",
            "Settings": settings,
            "Authentication": Authentication,
            "get_client": classmethod(get_client),
            **manifest.model_dump(include={"host", "description"}, exclude_none=True),
        },
    )


def declare_records(app: type[App], manifest: spec.App) -> None:
    """Make one table class for each record of an App file, in the module
    ``<package>.manifest``, which is only in memory. A record with a page for each row
    is a ``StoredSubject``, and each other record is a ``Model``. Each
    field is one column with the name of the field. Python knows the column as
    ``value_<position>``, so a name of an author is never an attribute of the class: a
    row is written and read by name through the table of the class. A ``many`` field
    that lists a record is no column: the listed record links to the row that holds it
    in the column ``_<owner>_id``, a name that no field can take. A counted field is no
    column either. A record without a page that a counted field with ``days`` ends at
    gets the column ``created_at``, which a record with a page has. A record that a
    workflow with ``skipUnchanged`` works on gets the column ``_versions``: for each
    such workflow, by its kind, the value of the field that changes and its version, as
    the last finished run of the workflow saved them. A ``file`` field is a ``FileField``,
    which links a file of Druks."""
    name = f"{app.package}.manifest"
    module = sys.modules[name] = importlib.util.module_from_spec(ModuleSpec(name, None))
    records = {record.name: record for record in manifest.records}
    records_with_pages = manifest.records_with_pages
    skipping = {workflow.record for workflow in manifest.workflows if workflow.runs.skip_unchanged}
    counted_by_days = manifest.records_counted_by_days
    owners = {}
    for record in manifest.records:
        for field in record.fields:
            if field.many and field.type in records:
                owners.setdefault(field.type, []).append(record)
    plain_types = {"number": float, "boolean": bool, "time": datetime, "approval": dict}
    services = {service.slug: service for service in registry.service_registry.declared()}
    for record in manifest.records:
        annotations = {}
        attributes = {}
        constraints = []

        if record.name in records_with_pages:
            base = models.StoredSubject
            attributes["subject_type"] = models.snake_name(record.name)
        else:
            base = models.Model
            annotations["id"] = Mapped[int]
            attributes["id"] = mapped_column(primary_key=True)
            if record.name in counted_by_days:
                annotations["created_at"] = Mapped[datetime]
                attributes["created_at"] = mapped_column(default=models.Base.utc_now)
        # A listed row belongs to one row of one of the records that list it.
        owner_links = []
        for owner in owners.get(record.name, []):
            owner_links.append(owner.link_column)
            annotations[owner.link_column] = Mapped[int | None]
            owner_table = f"{app.table_prefix}{models.snake_name(owner.name)}"
            attributes[owner.link_column] = mapped_column(
                ForeignKey(f"{owner_table}.id", ondelete="CASCADE")
            )
        title_attribute = None
        for position, field in enumerate(record.stored_fields):
            if field.many and field.type in records:
                continue
            attribute = f"value_{position}"
            if field.title:
                title_attribute = attribute
            if field.type == "file":
                # The check refuses a file as a key, so a file column is never unique.
                annotations[attribute] = Mapped[File | None]
                attributes[attribute] = FileField(field.name)
                continue
            column_type = []
            python_type = plain_types.get(field.type, str)
            if field.many:
                python_type = list
                if field.type == "time":
                    column_type = [Times]
            elif field.type in records:
                python_type = int
                column_type = [
                    ForeignKey(
                        f"{app.table_prefix}{models.snake_name(field.type)}.id", ondelete="SET NULL"
                    )
                ]
            elif field.type in services:
                # A row with a sign-in goes when its sign-in goes.
                column_type = [ForeignKey("vault.id", ondelete="CASCADE")]
            elif field.type == "user":
                # The column holds the id of the account, as each table of Druks does.
                column_type = [ForeignKey("accounts.id", ondelete="RESTRICT")]
            elif field.type == "number":
                column_type = [Number]
            annotations[attribute] = (
                Mapped[python_type] if field.key else Mapped[python_type | None]
            )
            # The key of a listed record is unique only among the rows of one owner row.
            attributes[attribute] = mapped_column(
                field.name, *column_type, unique=field.key and not owner_links
            )
            if field.key and field.type in services:
                # The check makes a field typed with a service the key, so the key names
                # the owner of the row. The row shows itself by the login of the sign-in.
                annotations["sign_in"] = Mapped[VaultSecret]
                attributes["sign_in"] = relationship(lazy="joined")
                attributes["owner_id"] = column_property(
                    select(VaultSecret.account_id)
                    .where(VaultSecret.id == attributes[attribute].column)
                    .scalar_subquery()
                )
                attributes["__str__"] = lambda self, service=services[field.type]: (
                    Connection(service, self.sign_in).login or self.sign_in.id
                )
            elif field.key:
                attributes["__str__"] = lambda self, key=attribute: str(getattr(self, key))
                if owner_links:
                    constraints.append(
                        UniqueConstraint(
                            *owner_links, field.name, postgresql_nulls_not_distinct=True
                        )
                    )
        if title_attribute:
            # A workflow can give a row its title after the row already has a key.
            fallback = attributes.get("__str__", base.__str__)
            attributes["__str__"] = lambda self, title=title_attribute, fallback=fallback: (
                getattr(self, title) or fallback(self)
            )
        if record.name in skipping:
            annotations["versions"] = Mapped[dict | None]
            attributes["versions"] = mapped_column("_versions", JSONB)
        # A model of Druks or of a Python app has a CamelCase name, and a relationship
        # finds a model by its class name, so the class takes the name of its app too.
        model = type(
            f"{app.name}_{record.name}",
            (RecordRows, base),
            {
                "__module__": name,
                "record": record,
                "records": records,
                "__tablename__": f"{app.table_prefix}{models.snake_name(record.name)}",
                "__annotations__": annotations,
                "__table_args__": tuple(constraints),
                **attributes,
            },
        )
        setattr(module, record.name, model)


def declare_instructions(
    instructions: list[spec.Instruction] | list[spec.Step],
    *,
    workflows: list[spec.AppWorkflow] | list[spec.Workflow],
    records: dict[str, spec.Record],
    step_files: dict[str, spec.Step],
    workflow_files: dict[str, spec.Workflow],
) -> dict[str, Instruction]:
    """Make one ``Instruction`` for each instruction of a manifest file, and for a Step
    file with a ``prompt``, by its name. Its contract has one field for each output
    that the agent gives. An output with a
    ``value`` is not in the contract, because Druks fills it. A row of an output with
    ``writes`` holds only its key and the fields that ``writes`` names. A call keeps the
    ``markdown`` output of the contract as its document, under the label of the output,
    or else its name. ``workflows`` and ``records`` are those of the file. An
    instruction with a ``browser`` gets a ``BrowserSession`` of its own, which its
    caller registers under the id of the instruction."""
    named = {instruction.name: instruction for instruction in instructions}
    declarations = {}
    for instruction in instructions:
        browser = None
        browser_client = None
        if instruction.browser:
            browser = BrowserSession(**instruction.browser.model_dump())
            browser_client = BrowserClient.PINCHTAB
        answers = {}
        document = None
        for output in instruction.outputs:
            if output.value:
                continue
            declaration = spec.list_declarations(
                output, instruction, workflows, records, named, step_files, workflow_files
            )[0]
            python_type = python_types.value_type(
                declaration, records, is_answer=True, writes=output.writes
            )
            answers[output.name] = (python_type | None if output.optional else python_type, ...)
            if declaration.type == "markdown" and not declaration.many:
                document = (output.name, output.label or output.name)
        contract = python_types.create_model(f"{instruction.name}_output", answers, ManifestOutput)
        contract.document = document
        declarations[instruction.name] = Instruction(
            contract=contract,
            prompt_text=instruction.prompt
            or constants.SKILLS_PROMPT.format(skills=", ".join(instruction.skills)),
            include_plugins=False,
            include_mcp=None,
            skills=tuple(instruction.skills),
            browser=browser,
            browser_client=browser_client,
            **instruction.model_dump(include={"description"}, exclude_none=True),
        )
    return declarations


def declare_workflows(
    app: type[App],
    manifest: spec.App,
    step_files: dict[str, spec.Step],
    workflow_files: dict[str, spec.Workflow],
) -> None:
    """Make one ``Workflow`` class for each workflow of an App file. The module of the
    class is ``<package>.manifest``, so the class finds its app. The subject of a
    workflow is the class of its record. A workflow with no record that takes the event
    of a watcher on a sign-in runs on that sign-in, a ``Connection``."""
    module = f"{app.package}.manifest"
    records = {record.name: record for record in manifest.records}
    instructions = {instruction.name: instruction for instruction in manifest.instructions}
    sign_in_services = {
        service.slug
        for service in registry.service_registry.declared()
        if service.Authentication.has_sign_in()
    }
    for workflow in manifest.workflows:
        attributes = {"__module__": module}
        if workflow.record:
            attributes["subject"] = getattr(sys.modules[module], workflow.record)
        elif workflow.runs.on_event and any(
            entry.type in sign_in_services for entry in workflow.inputs
        ):
            # The check lets such a workflow take only the event of a watcher on the
            # sign-in that the input holds.
            attributes["subject"] = Connection
        declare_workflow(
            workflow,
            records=records,
            workflows=manifest.workflows,
            instructions=instructions,
            step_files=step_files,
            workflow_files=workflow_files,
            attributes=attributes,
        )


def declare_workflow(
    workflow: spec.AppWorkflow | spec.Workflow,
    *,
    records: dict[str, spec.Record],
    workflows: list[spec.AppWorkflow],
    instructions: dict[str, spec.Instruction],
    step_files: dict[str, spec.Step],
    workflow_files: dict[str, spec.Workflow],
    attributes: dict,
) -> None:
    """Make the ``Workflow`` class of one workflow of a manifest file, with
    ``attributes`` in its body. The class keeps the workflow as ``manifest`` and
    ``records`` by name, which the start action and a finish read. Its input model holds
    the inputs of the file. An
    optional input that a start leaves out is empty: a ``default`` fills only the start
    action. An input named like a field of the record is never required, because the
    row has that field, and the run reads it there. ``workflows`` are the workflows of
    the file, which a change of a row starts. ``instructions``, ``step_files`` and
    ``workflow_files`` are those that the workflow can name, by name. A cron in
    ``onSchedule`` is the ``every`` of the class. The tick of a workflow with a record
    runs its ``dispatch``, which ``steps.declare_steps`` gives, and the tick of a
    workflow with no record is the run.
    ``steps.start_on_event`` receives each event that ``onEvent`` names, and
    ``steps.continue_waiting_runs`` receives ``oauth.apps_changed`` for a workflow that
    has a step with an ``actor``."""
    fields = records[workflow.record].fields if workflow.record else []
    field_names = {field.name for field in fields}
    inputs = {}
    for entry in workflow.inputs:
        python_type = python_types.value_type(spec.find_declaration(entry, fields), records)
        if entry.optional or entry.name in field_names:
            inputs[entry.name] = (python_type | None, None)
        else:
            inputs[entry.name] = (python_type, ...)
    every = None
    if workflow.runs.on_schedule and is_cron(workflow.runs.on_schedule):
        every = workflow.runs.on_schedule
    type(
        workflow.name,
        (Workflow,),
        {
            **attributes,
            **steps.declare_steps(
                workflow,
                records=records,
                workflows=workflows,
                instructions=instructions,
                step_files=step_files,
                workflow_files=workflow_files,
                givers=spec.list_typed_values(
                    workflow, records, instructions, step_files, workflow_files
                ),
            ),
            "kind": workflow.name,
            "manifest": workflow,
            "records": records,
            "text_answers": spec.list_text_answers(workflow, instructions, step_files),
            "_run_input_model": python_types.create_model(
                f"{workflow.name}_input", inputs, schemas.ManifestInput
            ),
            "_runs_wait_in_line": "subject" in attributes,
            "_max_depth": constants.MAX_HOPS,
            "_fingerprint": workflow.get_fingerprint(step_files),
            "every": every,
        },
    )
    for name in workflow.runs.on_event:
        signal(name).connect(steps.start_on_event)
    if spec.list_user_sign_ins(workflow):
        signal("oauth.apps_changed").connect(steps.continue_waiting_runs)
