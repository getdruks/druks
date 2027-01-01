"""Declare the apps of an app server in web: their App and Workflow classes, their webhooks and
their routes."""

import importlib.util
import logging
import sys
from collections.abc import Mapping, Sequence
from datetime import datetime
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import MappingProxyType, ModuleType
from typing import ClassVar

from blinker import signal
from fastapi import APIRouter, Depends, FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from druks import registry, workflows
from druks.accounts.dependencies import current_account
from druks.apps import App
from druks.apps.loader import mount
from druks.apps.schemas import Operation
from druks.browser.enums import BrowserClient
from druks.browser.sessions import BrowserSession
from druks.chat.dependencies import current_conversation
from druks.db import db_session
from druks.durable import exceptions as durable_exceptions
from druks.manifests import spec, watchers
from druks.manifests import steps as file_steps
from druks.manifests.constants import MAX_HOPS
from druks.mcp.server import current_tool_call, list_argument_rows
from druks.notifications.exceptions import InvalidChoiceError
from druks.sandbox.datastructures import Sandbox
from druks.schemas import InstructionOutput
from druks.services import Connection
from druks.services.base import ScopedService
from druks.ui.page import PageRoute
from druks.user_settings.models import SettingsOverride

from . import pages
from .client import AppServerClient
from .events import connect_events
from .exceptions import AppServerDownError
from .install.packages import find_frontend
from .routes import add_openapi_documents, make_api_router
from .runs.instructions import find_secret_field
from .runs.operations import run_in_app_server
from .schemas import AnyInput
from .webhooks import declare_webhook

logger = logging.getLogger(__name__)


class AppServerApp:
    """What the class of an app of an app server does in its own way. ``declare_manifest`` puts it
    before ``App`` in the bases of each such class. It is no subclass of ``App``, because Druks
    registers each one."""

    # The app server does not know the guest of a chat, so a guest can use no action.
    guest_operations: ClassVar[Sequence[str]] = ()
    # An author names the services on the same class, so each name here starts with "_".
    _routes: ClassVar[list[dict]]
    _pages: ClassVar[list[PageRoute]]
    _operations: ClassVar[dict[str, Operation]]
    _subject_types: ClassVar[list[str]]
    _frontend_dist: ClassVar[Path | None]
    # The events for which a watcher polls a sign-in that lists the app, and the events of its
    # Python subscribers.
    _sign_in_events: ClassVar[list[str]]
    _subscriber_events: ClassVar[list[str]]
    # The fields of its settings, as ``SettingsFieldResponse`` has them.
    _settings_fields: ClassVar[list[dict]]
    # The types of the values that the forms of its App file ask for.
    _form_types: ClassVar[list[str]]
    # When an install changed the code of the app. None when no install did.
    _code_changed_at: ClassVar[datetime | None]

    @classmethod
    def get_routers(cls, modules: list[ModuleType]) -> list[APIRouter]:
        return [
            pages.make_page_router(cls),
            # Core keeps the bytes of an upload.
            cls._get_upload_routes(),
            *pages.make_board_routers(cls),
            make_api_router(cls.app_server, cls._routes, cls),
        ]

    @classmethod
    async def on_startup(cls) -> None:
        await file_steps.enqueue_held_timers(await cls.app_server.list_held_timers(cls.name))

    @classmethod
    def frontend_dist(cls) -> Path | None:
        return cls._frontend_dist

    @classmethod
    def pages(cls) -> list[PageRoute]:
        return cls._pages

    @classmethod
    def operations(cls) -> dict[str, Operation]:
        return cls._operations

    @classmethod
    def subject_types(cls) -> list[str]:
        return cls._subject_types

    @classmethod
    async def has_subject(cls, session: AsyncSession, subject_type: str, subject_id: str) -> bool:
        return await pages.has_subject(cls, session, subject_type, subject_id)

    @classmethod
    def list_sign_in_events(cls) -> set[str]:
        return set(cls._sign_in_events)

    @classmethod
    def get_change_since(cls, asked_at: datetime) -> datetime | None:
        if cls._code_changed_at and cls._code_changed_at > asked_at:
            return cls._code_changed_at

    @classmethod
    def _list_app_server_settings(cls) -> list[dict]:
        return cls._settings_fields

    @classmethod
    def _list_setting_names(cls) -> list[str]:
        return [field["name"] for field in cls._settings_fields]

    @classmethod
    def _is_secret_setting(cls, field: str) -> bool:
        # The app server loads no app with a secret setting.
        return False

    @classmethod
    async def check_setting(cls, field: str, value, *, is_saving: bool = True):
        return await cls._ask_app_server("value", field=field, value=value, is_saving=is_saving)

    @classmethod
    async def list_settings_problems(cls) -> dict[str, str]:
        return await cls._ask_app_server("problems")

    @classmethod
    async def list_setting_choices(cls) -> dict[str, list[dict[str, str]]]:
        return await cls._ask_app_server("choices") if cls._settings_fields else {}

    @classmethod
    async def _ask_app_server(cls, asks: str, **question):
        """What the code of the app in the app server says about its settings, with the values
        that an operator saved."""
        overrides = await SettingsOverride.get_app_overrides(db_session(), cls.name)
        return await cls.app_server.ask_app_settings(cls.name, overrides, asks, **question)


class AppServerWorkflow:
    """What the class of a workflow of an app server does in its own way. ``declare_workflow``
    puts it before ``Workflow`` in the bases of each such class. It is no subclass of
    ``Workflow``, because Druks registers each one."""

    # An author names the services on the same class, so each name here starts with "_".
    # What core knows of the ``subject``, whose class is only in the app server: its ``type``, its
    # ``label``, and whether it ``has_owner``, the only account that sees it. None for a
    # workflow about nothing or about a sign-in.
    _row: ClassVar[dict | None]
    # What core shows of the file of the workflow: its ``label``, its ``description``, the slug
    # of its saved ``agent``, its ``steps``, its ``start_operation`` and its ``text_outputs``.
    # None for a workflow of Python code.
    _file: ClassVar[dict | None]
    # The fields of its ``Settings``, as ``SettingsFieldResponse`` has them.
    _settings_fields: ClassVar[list[dict]]
    # For a Workflow file: the events for which a watcher polls a sign-in that lists it.
    _sign_in_events: ClassVar[Sequence[str]] = ()

    @classmethod
    def _get_installed_file(cls) -> dict | None:
        """``_file``, or None when the class has a ``manifest``. The ``manifest`` goes first: it is
        the file that web has now, and the app server can still have the one of the last
        install."""
        return None if cls.manifest else cls._file

    @classmethod
    def get_label(cls) -> str:
        if file := cls._get_installed_file():
            return file["label"]
        return super().get_label()

    @classmethod
    def get_subject_label(cls) -> str | None:
        return cls._row["label"] if cls._row else super().get_subject_label()

    @classmethod
    def get_agent_slug(cls) -> str | None:
        if file := cls._get_installed_file():
            return file["agent"]
        return super().get_agent_slug()

    @classmethod
    def list_file_steps(cls) -> list[spec.WorkflowStep]:
        if file := cls._get_installed_file():
            return file["steps"]
        return super().list_file_steps()

    @classmethod
    def list_sign_in_events(cls) -> set[str]:
        return super().list_sign_in_events() if cls.manifest else set(cls._sign_in_events)

    @classmethod
    def _get_start_question(cls) -> str:
        file = cls._get_installed_file()
        if not file:
            return super()._get_start_question()
        _, arguments = current_tool_call.get() or (None, {})
        parts = [
            f"Start **{file['label']}**?",
            file["description"],
            "\n".join(list_argument_rows(arguments)),
        ]
        return "\n\n".join(filter(None, parts))

    @classmethod
    def _get_app_server_operation(cls) -> str | None:
        return cls._file["start_operation"] if cls._file else None

    @classmethod
    def _list_app_server_text_outputs(cls) -> list[str]:
        return cls._file["text_outputs"] if cls._file else []

    @classmethod
    def _has_rows_in_app_server(cls) -> bool:
        return bool(cls._row)

    @classmethod
    def _has_owned_rows(cls) -> bool:
        return cls._row["has_owner"] if cls._row else super()._has_owned_rows()

    @classmethod
    def _get_row_type(cls) -> str:
        return cls._row["type"] if cls._row else super()._get_row_type()

    @classmethod
    def _list_app_server_settings(cls) -> list[dict]:
        return cls._settings_fields

    @classmethod
    def _list_setting_names(cls) -> list[str]:
        return [field["name"] for field in cls._settings_fields]

    @classmethod
    async def _check_setting(cls, overrides: dict, field: str, value: object) -> object:
        return await cls.app_server.check_workflow_setting(cls.kind, overrides, field, value)

    @classmethod
    async def list_changed_fields(cls, session: AsyncSession, **approval: object) -> dict[str, str]:
        """Ask the app server, which has the row. Without its answer nobody can approve, and the
        question stays open."""
        try:
            return await cls.app_server.list_changed_fields(cls.kind, approval)
        except AppServerDownError as error:
            raise InvalidChoiceError(
                f"The app {cls.app} does not answer now, and your answer is not saved. Try "
                "again in a minute."
            ) from error
        except durable_exceptions.FatalError as error:
            raise InvalidChoiceError(str(error)) from error


def declare_manifest(
    app_server: AppServerClient,
    manifest: dict,
    package_folders: Sequence[Path] = (),
    code_changed_at: Mapping[str, datetime] = MappingProxyType({}),
) -> None:
    """Make the App class of each app of ``manifest`` that loaded in ``app_server``, its
    webhooks, and the Workflow class of each workflow, and listen to the events that they take.
    ``package_folders`` holds the files of the packages of the app server, for their frontends,
    and ``code_changed_at`` the time when the code of each module there changed.
    ``register_workflows()`` then gives the workflows to DBOS."""
    for app in manifest["apps"]:
        if app["status"] != "loaded":
            continue
        # The code of the app is only in the app server. Its package here is only in memory, so
        # Druks finds no module under it.
        package = f"druks_app_server_{app['name']}"
        sys.modules[package] = importlib.util.module_from_spec(
            ModuleSpec(package, None, is_package=True)
        )
        app_class = type(
            app["name"],
            (AppServerApp, App),
            {
                "name": app["name"],
                "package": package,
                "app_server": app_server,
                "icon": app["icon"],
                "description": app["description"],
                "has_app_file": app["has_app_file"],
                "_code_changed_at": code_changed_at.get(app["python"]),
                "_sign_in_events": app["sign_in_events"],
                "_settings_fields": app["settings"],
                "_form_types": app["form_types"],
                "_subscriber_events": [
                    taken["topic"] for taken in app["subscriptions"] if taken["is_python"]
                ],
                "_routes": app["routes"],
                "_frontend_dist": find_frontend(package_folders, app["package"]),
                **pages.declare_pages(app),
                **declare_services(app["services"]),
            },
        )
        registry.app_registry.register(app_class)
        declare_instructions(
            app["instructions"],
            app_class.instructions,
            app=app["name"],
        )
        for workflow in app["workflows"]:
            declare_workflow(app_server, workflow, {"__module__": f"{package}.workflows"})
        for webhook in app["webhooks"]:
            declare_webhook(app_class, webhook)
    declare_instructions(
        manifest["instructions"],
        registry.instruction_registry,
        app=None,
    )
    for workflow in manifest["workflows"]:
        # A declared service reads the ``name`` of the class that declares it.
        owner = {
            "app": None,
            "name": workflow["kind"],
            "_sign_in_events": workflow["sign_in_events"],
            **declare_services(workflow["services"]),
        }
        declare_workflow(app_server, workflow, owner)
    connect_events(manifest)


def declare_instructions(
    instructions: list[dict],
    instruction_registry: registry.Registry,
    *,
    app: str | None,
) -> None:
    """Declare each of ``instructions`` in web, so that Settings shows it and its model can
    change. ``app`` is None for those of the Workflow files and of the Step files."""
    for declared in instructions:
        id = declared["id"]
        browser = None
        if declared["browser"]:
            browser = BrowserSession(**declared["browser"])
        workflows.Instruction(
            contract=InstructionOutput,
            name=declared["name"],
            description=declared["description"],
            timeout=declared["timeout"],
            include_plugins=declared["include_plugins"],
            include_mcp=declared["include_mcp"],
            # A call with a secret that Druks does not have fails, in ``run_instruction``.
            secrets=tuple(filter(None, map(find_secret_field, declared["secrets"]))),
            # ast-grep-ignore: rule-2 -- None gives each enabled skill, and [] gives none.
            skills=None if declared["skills"] is None else tuple(declared["skills"]),
            browser=browser,
            browser_client=BrowserClient.PINCHTAB if browser else None,
        ).register(instruction_registry, id, app=app)


def declare_services(services: list[dict]) -> dict[str, ScopedService]:
    """The attributes that declare ``services`` on the class of an app or of a workflow."""
    attributes = {}
    for declared in services:
        service = registry.service_registry.get(declared["service"])
        if not service:
            logger.warning(
                "An app of the app server uses the service %s, and Druks does not have it.",
                declared["service"],
            )
            continue
        attributes[declared["name"]] = ScopedService(
            service,
            tuple(declared["scopes"]),
            is_allowed_by_person=declared["is_allowed_by_person"],
            is_shared=declared["is_shared"],
        )
    return attributes


def connect_app_server(
    api: FastAPI,
    app_server: AppServerClient,
    manifest: dict,
    package_folders: Sequence[Path] = (),
    code_changed_at: Mapping[str, datetime] = MappingProxyType({}),
) -> None:
    """Give web the apps and the workflows of ``app_server``, and put the routes of the apps on
    ``api``. Call it before ``create_mcp_app()``, which reads the routes, and before
    ``Run.list_changed``, which cancels the runs of a workflow that web does not know."""
    declare_manifest(app_server, manifest, package_folders, code_changed_at)
    watchers.configure_app_server(app_server)
    # No app can have the name "workflows".
    documents = {"workflows": manifest["openapi"]}
    for app in manifest["apps"]:
        if app["status"] == "loaded":
            mount(api, registry.get_app(app["name"]), [])
            documents[app["name"]] = app["openapi"]
    add_openapi_documents(api, documents)
    api.include_router(
        make_api_router(app_server, manifest["routes"], None),
        dependencies=[Depends(current_account), Depends(current_conversation)],
    )


def declare_workflow(app_server: AppServerClient, workflow: dict, owner_attributes: dict) -> None:
    """Make the Workflow class of ``workflow``. ``owner_attributes`` holds the attribute that says
    which app has it."""
    name = workflow["kind"].rpartition(".")[2]
    file = workflow["file"]
    if file:
        steps = [spec.WorkflowStep.model_validate(step) for step in file["steps"]]
        file = file | {"steps": steps}
    type(
        name,
        (AppServerWorkflow, workflows.Workflow),
        {
            **owner_attributes,
            "kind": name,
            "app_server": app_server,
            "run_multistep": run_in_app_server,
            # The class of the input is in the app server, which checks the input at the first call.
            "_run_input_model": AnyInput if workflow["input_schema"] else None,
            "_runs_wait_in_line": workflow["runs_wait_in_line"],
            "steps_reuse_sandbox": workflow["steps_reuse_sandbox"],
            "sandbox": _make_sandbox(workflow),
            "_fingerprint": workflow["fingerprint"],
            "_max_depth": MAX_HOPS if workflow["fingerprint"] else 0,
            "_checked_inputs": workflow["checked_inputs"],
            "_settings_fields": workflow["settings"],
            **({"subject": Connection} if workflow["is_on_sign_in"] else {}),
            "_row": workflow["row"],
            "_file": file,
            "text_answers": workflow["text_answers"],
            "every": workflow["every"],
            **(
                {
                    "schedule.tick": list_tick_starts,
                    "dispatch": classmethod(file_steps.run_tick),
                }
                if workflow["ticks_on_rows"]
                else {}
            ),
            **({"schedule.time": list_timer_starts} if workflow["has_timers"] else {}),
        },
    )
    if workflow["acts_as_user"]:
        signal("oauth.apps_changed").connect(file_steps.continue_waiting_runs)


@workflows.step(name="schedule.time")
async def list_timer_starts(
    self: workflows.Workflow, row_id: int, time: datetime, account_id: str | None
) -> list[dict]:
    """Ask the app server what the timer of the row starts, as ``manifests.steps.list_timer_starts``
    says. A timer that gets no answer fails, and Druks does not set it again."""
    timer = {"row_id": row_id, "time": time.isoformat(), "account_id": account_id}
    try:
        return await file_steps.name_accounts(
            await self.app_server.list_timer_starts(self.kind, timer)
        )
    except (AppServerDownError, durable_exceptions.FatalError) as error:
        logger.error(
            "The timer of %s at %s started no run on the row %d: %s",
            self.kind,
            timer["time"],
            row_id,
            error,
        )
        raise


@workflows.step(name="schedule.tick")
async def list_tick_starts(self: workflows.Workflow) -> dict:
    """Ask the app server for the rows of a tick, and list what it starts, as
    ``manifests.steps.list_tick_starts`` says. A row that a person removes after the answer
    of the app server still gets its run."""
    return await file_steps.check_tick_rows(await self.app_server.read_tick_rows(self.kind))


def _make_sandbox(workflow: dict) -> Sandbox:
    if declared := workflow["sandbox"]:
        # A sandbox with no script text reads a file, and the file is only in the app server.
        return Sandbox(**declared | {"script": declared["script"] or "\n"})
    return workflows.Workflow.sandbox
