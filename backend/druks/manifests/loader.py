import importlib.util
import sys
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import datetime
from importlib.machinery import ModuleSpec
from types import ModuleType

import httpx
import pydantic
from sqlalchemy import ForeignKey, UniqueConstraint, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, column_property, mapped_column, relationship

from druks import models, registry
from druks.apps import App
from druks.browser import BrowserClient, BrowserSession
from druks.secrets.models import VaultSecret
from druks.services import Connection, Service, auth
from druks.services.base import ScopedService
from druks.services.client import ServiceClient
from druks.services.exceptions import ServiceNotConnectedError
from druks.workflows import Instruction, Workflow

from . import (
    actions,
    constants,
    files,
    pages,
    python_types,
    schemas,
    spec,
    steps,
    watchers,
    workflow_body,
)
from .contracts import ManifestOutput
from .datastructures import WatchedCard
from .exceptions import ServiceFileError
from .models import RecordRow  # ast-grep-ignore: R21 -- models is druks.models


def list_scopes(
    workflows: list[spec.AppWorkflow] | list[spec.Workflow],
    records: list[spec.Record],
    manifests: files.ManifestSet,
) -> dict[str, set[str]]:
    """The scopes of each provider that a file with ``workflows`` and ``records`` asks for,
    by the slug of the service. A file writes ``access`` with the names that the service
    gives, such as ``gmail.read``."""
    clients = {
        slug: service.Authentication.get_client()
        for slug, service in registry.service_registry.list_sign_in_services().items()
    }
    events = []
    holders = []
    for record in records:
        if record.saves:
            events += record.saves.on_event
    for workflow in workflows:
        events += workflow.runs.on_event
        holders += [manifests.steps.get(step.uses, step) for step in workflow.steps]
    watchers_by_event = manifests.watchers_by_event
    holders += [watchers_by_event[event] for event in events if event in watchers_by_event]
    scopes = defaultdict(set)
    for holder in holders:
        for entry in holder.access:
            slug = entry.partition(".")[0]
            scopes[slug].update(clients[slug].get_scopes([entry]))
    return scopes


def list_app_services(manifest: spec.App, manifests: files.ManifestSet) -> dict[str, ScopedService]:
    user_sign_ins = {
        service for workflow in manifest.workflows for service in workflow.list_user_sign_ins()
    }
    watched = {
        watcher.watches
        for event, watcher in manifests.watchers_by_event.items()
        if manifest.list_saving_records(event)
    }
    sign_in_services = registry.service_registry.list_sign_in_services()
    shared = watched & sign_in_services.keys()
    used = {
        *(field.type for record in manifest.records for field in record.fields),
        *(entry.type for workflow in manifest.workflows for entry in workflow.inputs),
        *user_sign_ins,
        *shared,
    }
    scopes = list_scopes(manifest.workflows, manifest.records, manifests)
    scoped = {}
    for slug, service in sign_in_services.items():
        if slug in used:
            scoped[slug] = ScopedService(
                service,
                tuple(sorted(scopes[slug])),
                # The user of a step with an ``actor``, and the person whose sign-in a record
                # saves, choose the app on a sign-in.
                is_allowed_by_person=slug in user_sign_ins | shared,
                # A record shows the items of a watched sign-in to each person who can use
                # the app.
                is_shared=slug in shared,
            )
    return scoped


def declare_app(manifest: spec.App, manifests: files.ManifestSet) -> None:
    """Make the App class of an App file and register it, with its instructions and its
    tables. The ``Definitions`` of a release hold its workflows, because a Step file that
    they use can change while Druks runs."""
    package = manifest.python
    if not package:
        # The app has no Python code. Its package is only in memory, so Druks finds no
        # module and no folder under it.
        package = f"druks_manifest_{manifest.name}"
        sys.modules[package] = importlib.util.module_from_spec(
            ModuleSpec(package, None, is_package=True)
        )
    described = manifest.model_dump(include={"name", "icon", "description"}, exclude_none=True)
    app = type(
        manifest.name,
        (App,),
        {
            **list_app_services(manifest, manifests),
            **described,
            "package": package,
            "has_app_file": True,
            "manifest": manifest,
            "guest_operations": manifest.list_guest_operations(),
            "_get_action_routes": classmethod(actions.get_routes),
            "discover": classmethod(pages.discover),
            "on_startup": classmethod(workflow_body.set_held_timers),
        },
    )
    for instruction_id, instruction in declare_instructions(manifest, manifests).items():
        instruction.register(app.instructions, instruction_id, app=app.name)
    # ``App.workflows`` reads the registry of the class here.
    app._workflows = registry.AppFileRegistry(app)
    registry.app_registry.register(app)
    declare_records(app, manifest)


def declare_workflow_file(manifest: spec.Workflow, manifests: files.ManifestSet) -> type[Workflow]:
    declared = declare_instructions(manifest, manifests)
    for instruction_id, instruction in declared.items():
        instruction.identify(instruction_id)
    attributes = {"app": None}
    input_types = {entry.type for entry in manifest.inputs}
    sign_in_services = {
        slug: service
        for slug, service in registry.service_registry.list_sign_in_services().items()
        if slug in input_types
    }
    watched = {
        watcher.watches
        for event, watcher in manifests.watchers_by_event.items()
        if event in manifest.runs.on_event and watcher.watches in sign_in_services
    }
    # A workflow that takes the event of a watcher on a sign-in runs on that sign-in, and a
    # person allows the workflow on it.
    if watched:
        scopes = list_scopes([manifest], [], manifests)
        # A ``ScopedService`` reads the ``name`` of the class that declares it.
        attributes |= {"subject": Connection, "name": manifest.name}
        attributes |= {
            # A name with a dot is no Python name, so it never hides a method of Workflow.
            f"service.{slug}": ScopedService(
                sign_in_services[slug], tuple(sorted(scopes[slug])), is_allowed_by_person=True
            )
            for slug in watched
        }
    return declare_workflow(
        manifest,
        records={},
        instructions=manifest.instructions_by_name,
        declared=declared,
        manifests=manifests,
        attributes=attributes,
    )


def declare_step_file(manifest: spec.Step) -> Instruction:
    """The instruction of a Step file with a ``prompt``."""
    [(instruction_id, instruction)] = declare_instructions(manifest, files.ManifestSet()).items()
    instruction.identify(instruction_id)
    return instruction


def declare_event(manifest: spec.Watcher) -> type[pydantic.BaseModel]:
    name = manifest.emits.name
    # A call or a poll gives each field any value that becomes JSON, so the fields have no
    # type.
    event = pydantic.create_model(name, **dict.fromkeys(manifest.emits.field_names, (object, None)))
    event.event_label = manifest.emits.label or ""
    # ``starts.SignInDelivery`` reads the key and the title of the item of the event here.
    event.emits = manifest.emits
    event.watches = manifest.watches
    return event


def declare_watcher(manifest: spec.Watcher) -> type[Workflow]:
    service = registry.service_registry.get_declared(manifest.watches)
    authentication = service.Authentication
    # Each run names what it polls, so only a watcher that always polls sign-ins declares
    # ``Connection``.
    polls_only_sign_ins = authentication.has_sign_in() and not authentication.has_key_or_sign_in()
    return type(
        manifest.name,
        (watchers.WatcherWorkflow,),
        {
            "app": None,
            "kind": manifest.name,
            "subject": Connection if polls_only_sign_ins else WatchedCard,
            # Not ``manifest``: ``starts.EventDelivery`` reads ``runs.on_event`` of each
            # workflow that has one.
            "watcher": manifest,
            "service": service,
            "every": manifest.runs.on_schedule,
            "_fingerprint": manifest.get_fingerprint({}),
        },
    )


class ServiceFileClient(ServiceClient):
    """Raises ``ServiceNotConnectedError`` when the card lacks a secret that has a
    ``header``. Its errors show no secret as the client sent it."""

    error = ServiceFileError

    def __init__(self, manifest: spec.Service, card: dict[str, str]) -> None:
        self.name = manifest.name
        self.url = f"https://{manifest.host}"
        self.headers = {}
        for secret in manifest.secrets:
            if not secret.header:
                continue
            # A card that an admin connected before the file named the secret lacks it.
            if secret.name not in card:
                raise ServiceNotConnectedError(
                    self.name,
                    f"The card of {self.name} has no '{secret.name}', which its Service "
                    "file names. Paste it in Settings → Connections.",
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
                # Only the type of the error, and ``from None``: the message of a transport
                # error can quote a header, and so a secret.
                raise ServiceFileError(
                    f"Druks could not reach {self.name} for {method} {self.url}{path}: "
                    f"{type(error).__name__}. Check the host of the Service file and the "
                    "secrets of its card."
                ) from None
            yield response

    def get_error_message(self, response: httpx.Response) -> str:
        answer = super().get_error_message(response)
        for value in self.headers.values():
            # An API can quote the key of a value such as "Bearer <key>" with no "Bearer".
            for secret in (value, *value.split()[-1:]):
                answer = answer.replace(secret, "<redacted>")
        return answer


def declare_service(manifest: spec.Service) -> type[Service]:
    secret_headers = {secret.name: secret.header for secret in manifest.secrets}

    class Authentication(auth.Authentication):
        @classmethod
        def get_auth(cls, name: str, row: VaultSecret) -> tuple[str, str]:
            header = secret_headers.get(name.removeprefix(f"{cls.service.slug}_"))
            if header:
                # The secrets proxy of a box sends the secret alone in its header, as
                # ``ServiceFileClient`` does.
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
    return type(
        manifest.name,
        (Service,),
        {
            # Only a name. The check tells a service of a file from a Python one by it.
            "__module__": f"druks_manifest_{manifest.name}",
            "Settings": settings,
            "Authentication": Authentication,
            "get_client": classmethod(get_client),
            **manifest.model_dump(include={"host", "description"}, exclude_none=True),
        },
        is_registered=False,
    )


def declare_records(app: type[App], manifest: spec.App) -> None:
    name = f"{app.package}.manifest"
    module = sys.modules[name] = importlib.util.module_from_spec(ModuleSpec(name, None))
    for record in manifest.records:
        declare_record(app, manifest, record, module)


def declare_record(
    app: type[App], manifest: spec.App, record: spec.Record, module: ModuleType
) -> None:
    records = manifest.records_by_name
    # A listed row belongs to one row of one of the records that list it.
    owners = [owner for owner in manifest.records if owner.find_list_of(record)]
    annotations = {}
    attributes = {}
    constraints = []
    if record.name in manifest.records_with_pages:
        base = models.StoredSubject
        attributes["subject_type"] = models.snake_name(record.name)
    else:
        base = models.Model
        annotations["id"] = Mapped[int]
        attributes["id"] = mapped_column(primary_key=True)
        # A count over ``days`` needs the time of each row. A ``StoredSubject`` has it.
        if record.name in manifest.records_counted_by_days:
            annotations["created_at"] = Mapped[datetime]
            attributes["created_at"] = mapped_column(default=models.Base.utc_now)
    # No field can take the name of a link column.
    for owner in owners:
        owner_table = f"{app.table_prefix}{models.snake_name(owner.name)}"
        annotations[owner.link_column] = Mapped[int | None]
        attributes[owner.link_column] = mapped_column(
            ForeignKey(f"{owner_table}.id", ondelete="CASCADE")
        )
    for position, field in enumerate(record.stored_fields):
        if field.lists_rows(records):
            continue
        # So that a name of an author is never an attribute of the class. A row is written
        # and read by name through the table.
        attribute = f"value_{position}"
        # The key of a listed record is unique only among the rows of one owner row.
        annotations[attribute], attributes[attribute] = field.get_type(records).make_column(
            app.table_prefix, is_unique=field.key and not owners
        )
        if not field.key:
            continue
        if service := field.find_sign_in_service():
            # The check makes a field that holds a sign-in the key, so the key names the
            # owner of the row. The row shows itself by the login of the sign-in.
            annotations["sign_in"] = Mapped[VaultSecret]
            attributes["sign_in"] = relationship(lazy="joined")
            attributes["owner_id"] = column_property(
                select(VaultSecret.account_id)
                .where(VaultSecret.id == attributes[attribute].column)
                .scalar_subquery()
            )
            attributes["key_text"] = lambda self, service=service: (
                Connection(service, self.sign_in).login or "Account removed"
            )
        elif owners:
            # A row leaves the links of its other owners empty. Nulls that differ would let
            # a key repeat.
            links = [owner.link_column for owner in owners]
            constraints.append(
                UniqueConstraint(*links, field.name, postgresql_nulls_not_distinct=True)
            )
    # For each workflow with ``skipUnchanged``, by its kind, the value and the version that
    # its last finished run saved.
    skipping = {workflow.record for workflow in manifest.workflows if workflow.runs.skip_unchanged}
    if record.name in skipping:
        annotations["versions"] = Mapped[dict | None]
        attributes["versions"] = mapped_column("_versions", JSONB)
    # A model of Druks or of a Python app has a CamelCase name, and a relationship finds a
    # model by its class name, so the class takes the name of its app too.
    model = type(
        f"{app.name}_{record.name}",
        (RecordRow, base),
        {
            "__module__": module.__name__,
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
    manifest: spec.App | spec.Workflow | spec.Step, manifests: files.ManifestSet
) -> dict[str, Instruction]:
    """By the id of each instruction, as ``Manifest.list_instructions`` gives it."""
    records = manifest.records_by_name
    declarations = {}
    for instruction_id, instruction in manifest.list_instructions().items():
        browser = instruction.browser or spec.Browser()
        hidden_names = set()
        for workflow in manifest.list_workflows().values():
            if workflow.record and workflow.uses_instruction(instruction.name):
                fields = records[workflow.record].fields
                hidden_names |= {field.name for field in fields if field.is_hidden}
        answers = {}
        document = None
        for output in instruction.outputs:
            # Druks fills an output with a ``value``, so the agent does not give it.
            if output.value:
                continue
            declaration = manifests.get_output_declaration(manifest, instruction, output)
            python_type = python_types.value_type(
                declaration, records, is_answer=True, writes=output.writes
            )
            answers[output.name] = (python_type | None if output.optional else python_type, ...)
            # A person reads the document of a call, and a hidden field is only for steps.
            if (
                declaration.get_type(records).is_document
                and not declaration.many
                and output.name not in hidden_names
            ):
                document = (output.name, output.label or output.name)
        contract = python_types.create_model(f"{instruction.name}_output", answers, ManifestOutput)
        contract.document = document
        declarations[instruction_id] = Instruction(
            contract=contract,
            prompt_text=instruction.prompt
            or constants.SKILLS_PROMPT.format(skills=", ".join(instruction.skills)),
            include_plugins=False,
            include_mcp=None,
            skills=tuple(instruction.skills),
            browser=BrowserSession(**browser.model_dump()),
            browser_client=BrowserClient.PINCHTAB,
            **instruction.model_dump(include={"description"}, exclude_none=True),
        )
    return declarations


def declare_workflows(
    app: type[App], manifest: spec.App, manifests: files.ManifestSet
) -> dict[str, type[Workflow]]:
    """By kind. ``manifest`` is the App file of ``app`` in any release, and ``manifests`` holds
    the files of that release. The classes work on the tables of ``app``, which are those of
    the file that this process loaded."""
    module = f"{app.package}.manifest"
    records = manifest.records_by_name
    declared = declare_instructions(manifest, manifests)
    for instruction_id, instruction in declared.items():
        instruction.identify(instruction_id, app=app.name)
    instructions = manifest.instructions_by_name
    classes = {}
    for workflow in manifest.workflows:
        attributes = {"__module__": module, "app": app.name}
        if workflow.record:
            attributes["subject"] = getattr(sys.modules[module], workflow.record)
        elif workflow.runs.on_event and any(
            entry.find_sign_in_service() for entry in workflow.inputs
        ):
            # The check lets such a workflow take only the event of a watcher on the
            # sign-in that the input holds.
            attributes["subject"] = Connection
        workflow_class = declare_workflow(
            workflow,
            records=records,
            instructions=instructions,
            declared=declared,
            manifests=manifests,
            attributes=attributes,
        )
        classes[workflow_class.kind] = workflow_class
    return classes


def declare_workflow(
    workflow: spec.AppWorkflow | spec.Workflow,
    *,
    records: dict[str, spec.Record],
    instructions: dict[str, spec.Instruction],
    declared: dict[str, Instruction],
    manifests: files.ManifestSet,
    attributes: dict,
) -> type[Workflow]:
    """``declared`` holds the ``Instruction`` of each of ``instructions``, by its id."""
    fields = records[workflow.record].fields_by_name if workflow.record else {}
    declarations = workflow.list_input_declarations(records)
    inputs = {}
    for entry in workflow.inputs:
        python_type = python_types.value_type(declarations[entry.name], records)
        # A run reads an input with the name of a field from the row. A ``default`` fills
        # only the start action, so an optional input that a start leaves out is empty.
        if entry.optional or entry.name in fields:
            inputs[entry.name] = (python_type | None, None)
        else:
            inputs[entry.name] = (python_type, ...)
    givers = manifests.list_typed_values(workflow, records, instructions)
    runners = steps.StepRunner.make_all(
        workflow, givers, records=records, instructions=instructions, manifests=manifests
    )
    for runner in runners.values():
        attributes = attributes | runner.declare()
    # With no record, a tick is the run itself, so it needs no other base.
    base = workflow_body.ManifestWorkflow
    if workflow.record and workflow.runs.cron:
        base = workflow_body.TickedWorkflow
    elif workflow.record and workflow.runs.time_field:
        base = workflow_body.TimedWorkflow
    names = workflow.list_named_files()
    used = [
        declare_step_file(step_file)
        for name, step_file in manifests.steps.items()
        if name in names and step_file.prompt
    ]
    kind = workflow.name
    if app := attributes["app"]:
        kind = f"{app}.{workflow.name}"
    return type(
        workflow.name,
        (base,),
        {
            **attributes,
            "kind": kind,
            "manifest": workflow,
            # A run asks for the instructions of its own release, also of its Step files.
            "instructions": declared | {instruction.id: instruction for instruction in used},
            "records": records,
            "givers": givers,
            "runners": runners,
            "text_answers": manifests.list_text_answers(workflow, instructions),
            "_run_input_model": python_types.create_model(
                f"{workflow.name}_input", inputs, schemas.ManifestInput
            ),
            "_runs_wait_in_line": "subject" in attributes,
            "_max_depth": constants.MAX_HOPS,
            "_fingerprint": workflow.get_fingerprint(manifests.steps),
            "every": workflow.runs.cron,
        },
    )
