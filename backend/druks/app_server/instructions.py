"""The instructions of an app server in web. Core runs the agent, and the app server has the code of
the app: the prompt, and the contract that reads the answer."""

import logging
from functools import partial
from types import SimpleNamespace

from dbos import DBOS, StepOptions
from sqlalchemy.ext.asyncio import AsyncSession

from druks import registry, workflows
from druks.browser.enums import BrowserClient
from druks.browser.sessions import BrowserSession
from druks.durable.exceptions import FatalError
from druks.files import File
from druks.manifests import steps as file_steps
from druks.prompts.resolver import resolve_override
from druks.sandbox.datastructures import SandboxSecret
from druks.schemas import InstructionOutput
from druks.services.base import ScopedService, ServiceField
from druks.workspaces import RepoWorkspace, Workspace

from .copies import read_current
from .errors import load_error
from .exceptions import RunFailedError
from .schemas import SavedFile

logger = logging.getLogger(__name__)


class AppServerCallCode(workflows.CallCode):
    """The ``CallCode`` of ``operation``, an instruction that the body of ``run`` called. The
    app server answers for its code. ``call`` is the call that the app server answered with the
    operation."""

    def __init__(self, run: workflows.Workflow, operation: dict, call: dict) -> None:
        self.workflow = run
        self.operation = operation
        self.call = call
        self.files = [File(id=id) for id in operation["files"]]

    def get_schema(self) -> dict:
        return self.operation["schema"]

    async def load(self, session: AsyncSession) -> None:
        self.files = await workflows.check_files(session, self.files)
        self.override = None
        if name := self.operation["prompt"]:
            self.override = await resolve_override(name, repo=self.operation["repo"])

    async def render(self, runner: Workspace, call_id: str) -> str:
        answer = await self._ask(
            "prompt",
            ssh_username=runner.host.ssh_username,
            paths={file.id: await file.upload(runner.host, call_id) for file in self.files},
            override=self.override,
        )
        return answer["text"]

    async def read_output(self, output: object, runner: Workspace, call_id: str) -> None:
        answer = await self._ask("output", output=output)
        saved = {}
        if "files" in answer:
            files = {path: File(path=path) for path in answer["files"]}
            await self._save_files(list(files.values()), runner, call_id)
            saved = describe_files(files)
            answer = await self._ask("output", output=output, files=saved)
        self.event = answer["event"]
        self.artifact = answer["artifact"]
        # The app server reads the output again on each replay, with the contract.
        self.result = {"output": output, "files": saved}

    def get_result(self) -> dict:
        return self.result

    async def _ask(self, asks: str, **facts: object) -> dict:
        return await ask_app_server(self.workflow, self.operation, self.call, asks, **facts)


async def ask_app_server(
    run: workflows.Workflow, operation: dict, call: dict, asks: str, **facts: object
) -> dict:
    """What the app server answers about ``operation`` while core does it. ``call`` is the call that
    the app server answered with the operation."""
    question = {"op": operation["op"], "name": operation["name"], "asks": asks, **facts}
    answer = await run.app_server.take_step(
        run.workflow_id, call | {"question": question}, partial(read_current, run, call)
    )
    if answer["op"] in ("failed", "mismatch"):
        raise get_end_error(answer)
    if "error" in answer:
        raise load_error(operation["name"], answer["error"])
    return answer


def describe_files(files: dict[str, File]) -> dict[str, dict]:
    """The facts of ``files``, stored files by the path that the app gave."""
    return {path: SavedFile.model_validate(file).model_dump() for path, file in files.items()}


def set_workspace(run: workflows.Workflow, checkout: dict | None = None) -> None:
    """Give ``run`` the workspace of its next operation. ``checkout`` holds the repository of
    a subject. The classes of the subject and of the workspace are in the app server."""
    run.subject = None
    run.workspace_class = file_steps.PinnedWorkspace if run.pin else Workspace
    if checkout:
        run.subject = SimpleNamespace(**checkout)
        run.workspace_class = RepoWorkspace


async def run_instruction(run: workflows.Workflow, operation: dict, call: dict) -> dict:
    """Run the instruction that the body of ``run`` called. Its result is the output of the
    agent, and the files that core stored for it, by the path that the agent gave."""
    if "error" in operation:
        raise load_error(operation["name"], operation["error"])
    instruction = registry.get_instruction(operation["id"])
    if not instruction:
        raise FatalError(
            f"Druks has no instruction {operation['id']}. Install the app or the file that "
            "declares it."
        )
    # A declared secret of a service that this Druks does not have stops the call here.
    get_secret_fields(operation["declared_secrets"])
    secrets = get_secret_fields(operation["secrets"])
    set_workspace(run, operation["checkout"])
    if grants := operation["grants"]:
        if grants["sign_ins"]:
            await DBOS.run_step_async(
                StepOptions(name=f"{run.kind}.{operation['name']}.sign_ins"),
                file_steps.check_held_sign_ins,
                run,
                operation["step"],
                grants,
            )

        async def read_token(sign_in_id: str, access: str) -> SandboxSecret:
            return await DBOS.run_step_async(
                StepOptions(name=f"{run.kind}.{operation['name']}.github"),
                file_steps.get_github_token,
                sign_in_id,
                access,
            )

        secrets = await file_steps.get_run_secrets(run, grants, read_token)
    return await instruction(
        agent_id=operation["agent_id"],
        step=operation["step"],
        secrets=secrets,
        agent_services=operation["agent_services"],
        _code=AppServerCallCode(run, operation, call),
    )


def get_secret_fields(names: list[str]) -> tuple[ServiceField, ...]:
    fields = []
    for name in names:
        field = find_secret_field(name)
        if not field:
            raise FatalError(
                f"Druks has no secret {name}. Turn on the service {name.partition('.')[0]} in "
                "druks.toml, or run the app in web when the app itself declares the service."
            )
        fields.append(field)
    return tuple(fields)


def find_secret_field(name: str) -> ServiceField | None:
    slug, _, field = name.partition(".")
    service = registry.service_registry.get(slug)
    return vars(service.fields).get(field) if service else None


def get_end_error(answer: dict) -> FatalError:
    """The error of a run that ``answer`` ends."""
    if answer["op"] == "failed":
        return RunFailedError(
            answer["error"],
            code=answer["code"],
            broadcast_topic=answer["broadcast_topic"],
            broadcast_facts=answer["broadcast_facts"],
        )
    if unread := answer.get("unread"):
        return FatalError(
            f"The code of the workflow cannot read the saved result of its operation "
            f"{answer['position']}, '{answer['expected']}': {unread} Retry the workflow to do "
            "this operation again."
        )
    return FatalError(
        f"The workflow took another way than before. Its operation {answer['position']} was "
        f"'{answer['expected']}', and it is now '{answer['found']}'."
    )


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
