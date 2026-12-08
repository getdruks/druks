"""How a Watcher file polls its service. Each tick of its cron starts one run for each
vault row that it polls: each sign-in of the service that something listens to, or the
card of a service that people do not sign in to. A run reads the position of its vault
row in ``<kind>.watcher.read``, runs the script of the file as a process on the app
server in ``<kind>.watcher.run``, and saves the new position and publishes the event of
each new item in ``<kind>.watcher.save``."""

import asyncio
import contextlib
import logging
import os
import signal
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Self

from blinker import signal as event_signal
from dbos import DBOS, WorkflowSerializationFormat
from pydantic import ConfigDict, ValidationError, create_model
from pydantic_core import to_json
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from druks import registry, signals
from druks.durable import FatalError
from druks.durable.engine import bound_session, step_session
from druks.exceptions import PermissionDenied
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.services import Connection, Service
from druks.services.exceptions import (
    OauthRefreshError,
    ServiceDisabledError,
    ServiceNotConnectedError,
)
from druks.workflows import Subject, Workflow, step

from . import schemas, steps
from .models import WatcherPosition

logger = logging.getLogger(__name__)

# How long the script of a watcher runs before Druks stops it, in seconds.
TIME_LIMIT = 60
# How much a script can print on stdout, in bytes.
MAX_STDOUT = 1024 * 1024


@dataclass(frozen=True, slots=True, kw_only=True)
class WatchedSignIn(Subject):
    """A sign-in that a watcher polls. Its id is the id of its vault row, and it shows
    itself by the login of the sign-in. It has the owner ``owner_id``, the account that
    signed in, so only that account sees a run on it (``Run.is_hidden_from``)."""

    owner_id: str
    login: str

    def __str__(self) -> str:
        return self.login

    @classmethod
    async def get_or_none(cls, id: str) -> Self | None:
        async with bound_session() as session:
            row = await session.get(VaultSecret, id)
        service = (
            registry.service_registry.get(row.audience.removeprefix("service:")) if row else None
        )
        return cls.from_row(service, row) if service and row.account_id else None

    @classmethod
    def from_row(cls, service: type[Service], row: VaultSecret) -> Self:
        names = Connection(service, row).names
        return cls(id=row.id, owner_id=row.account_id, login=names[0] if names else row.id)


class WatchedCard(Subject):
    """The card of a service that people do not sign in to, which a watcher polls. Its
    id is the slug of the service, because a service with no card yet has no vault row,
    and its run must still start and fail."""


def is_taken(name: str) -> bool:
    """Whether something takes the event ``name``: the ``saves`` of a record, the
    ``onEvent`` of a workflow, or a Python subscriber."""
    return any(event_signal(name).receivers_for(name))


def has_subscriber(name: str) -> bool:
    """Whether a Python subscriber takes the event ``name``. The loader connects
    ``steps.start_on_event`` for each record and each workflow of a file."""
    return any(
        receiver is not steps.start_on_event for receiver in event_signal(name).receivers_for(name)
    )


def declare_body(manifest: schemas.Watcher, service: type[Service]) -> dict[str, Callable]:
    """The ``dispatch``, the body and the ``@step`` methods of the ``Workflow`` class of
    the Watcher file ``manifest``, which polls ``service``."""
    is_sign_in = service.Authentication.has_sign_in()
    failure = f"The watcher '{manifest.name}'"

    async def tick(self: Workflow) -> dict:
        """Start one run for each vault row that the watcher polls, as the owner of the
        row, or one run on the card as the default account. A start in the step of the
        tick is in its transaction, so a replay of the tick starts nothing again."""
        started = []
        async with step_session() as session:
            if is_sign_in:
                subjects = [
                    (WatchedSignIn.from_row(service, row), row.account_id)
                    for row in await list_polled(session, manifest, service)
                ]
            else:
                subjects = [(WatchedCard(id=service.slug), None)]
            for subject, account_id in subjects:
                # One refused account does not stop the other starts.
                try:
                    run_id = await self.start(subject=subject, account_id=account_id)
                except PermissionDenied as error:
                    logger.info("The tick of %s did not start a run: %s", self.kind, error)
                    continue
                started.append({"run": run_id})
        return {"started": started}

    async def dispatch(cls: type[Workflow]) -> None:
        # A tick has no run, so the step runs on a bare instance, which holds nothing.
        result = await getattr(cls(), "watcher.tick")()
        await DBOS.set_event_async(
            "tick", result, serialization_type=WorkflowSerializationFormat.PORTABLE
        )

    async def read(self: Workflow) -> dict:
        """The vault row of the run, its position, and the run that wrote it. No row of
        the watcher means the position null, and no run."""
        if is_sign_in:
            secret_id = self._subject["id"]
        else:
            try:
                secret_id = (await get_service(manifest).get()).id
            except ServiceNotConnectedError as error:
                raise FatalError(f"{failure} did not run: {error}") from error
        async with step_session() as session:
            saved = await session.get(WatcherPosition, (manifest.name, secret_id))
        return {
            "secret_id": secret_id,
            "position": saved.position if saved else None,
            "run_id": saved.run_id if saved else None,
        }

    async def run(self: Workflow, secret_id: str, position: Any) -> dict:
        """Run the script with ``position`` and the secrets of the vault row
        ``secret_id``, and return its answer. The secrets stay in this step."""
        try:
            async with step_session() as session:
                secrets = await get_secrets(session, manifest, secret_id, is_sign_in=is_sign_in)
        except (ServiceNotConnectedError, OauthRefreshError) as error:
            raise FatalError(f"{failure} did not run: {error}") from error
        command = [steps.COMMANDS[manifest.shell or "bash"], "-c", manifest.run]
        stdout = await run_script(
            command,
            to_json({"position": position}),
            {"PATH": os.environ["PATH"], **secrets},
            failure=failure,
        )
        return read_answer(stdout, manifest, failure=failure)

    async def save(self: Workflow, read: dict, answer: dict) -> int:
        """Save the position of ``answer`` over the position that ``read`` read, and
        publish its events. A run writes nothing and publishes nothing when another run
        wrote the position after the read. Return how many events it published."""
        key = {"name": manifest.name, "secret_id": read["secret_id"]}
        written = {"position": answer["position"], "run_id": self.workflow_id}
        async with step_session() as session:
            if read["run_id"]:
                statement = (
                    update(WatcherPosition)
                    .where(
                        WatcherPosition.name == manifest.name,
                        WatcherPosition.secret_id == read["secret_id"],
                        WatcherPosition.run_id == read["run_id"],
                    )
                    .values(**written)
                )
            else:
                statement = (
                    insert(WatcherPosition).values(**key, **written).on_conflict_do_nothing()
                )
            if not (await session.execute(statement.returning(WatcherPosition.name))).first():
                logger.info(
                    "%s: another run wrote the position of %s since this run read it, so "
                    "this run saves nothing and publishes nothing.",
                    failure,
                    read["secret_id"],
                )
                return 0
            sign_in = {"sign_in": read["secret_id"]} if is_sign_in else {}
            for item in answer["events"]:
                await signals.publish(manifest.emits.name, **item, **sign_in)
        return len(answer["events"])

    async def run_multistep(self: Workflow) -> int:
        position = await getattr(self, "watcher.read")()
        answer = await getattr(self, "watcher.run")(position["secret_id"], position["position"])
        return await getattr(self, "watcher.save")(position, answer)

    # A step is the attribute ``watcher.<name>``, so this name is the name of no step.
    return {
        "watcher.tick": step(tick),
        "watcher.read": step(read),
        "watcher.run": step(run),
        "watcher.save": step(save),
        "dispatch": classmethod(dispatch),
        "run_multistep": run_multistep,
    }


def get_service(manifest: schemas.Watcher) -> type[Service]:
    """The service that ``manifest`` watches. ``ServiceDisabledError`` when druks.toml
    turns it off."""
    service = registry.service_registry.get(manifest.watches)
    if not service:
        raise ServiceDisabledError(manifest.watches)
    return service


async def list_polled(
    session: AsyncSession, manifest: schemas.Watcher, service: type[Service]
) -> list[VaultSecret]:
    """The live sign-ins of ``service`` that the watcher ``manifest`` polls, in the order
    of their creation. With a Python subscriber of its event, it polls each one. Else it
    polls each one that a row holds as the key of a record whose workflow takes the event
    in ``onEvent``."""
    rows = [
        row
        for row in await VaultSecret.list_connections(session, Audience.service(service.slug))
        # The grant of the service itself belongs to nobody.
        if row.account_id
    ]
    if has_subscriber(manifest.emits.name):
        return rows
    held = set()
    for listener in registry.iter_workflows():
        workflow = vars(listener).get("manifest")
        if workflow and workflow.record and manifest.emits.name in workflow.runs.on_event:
            key = next(field for field in listener.records[workflow.record].fields if field.key)
            if key.type == service.slug:
                held |= set(await session.scalars(select(listener.subject.__table__.c[key.name])))
    return [row for row in rows if row.id in held]


async def get_secrets(
    session: AsyncSession, manifest: schemas.Watcher, secret_id: str, *, is_sign_in: bool
) -> dict:
    """The variables of the secrets of the vault row ``secret_id``. A sign-in is the slug
    of the service in upper case, with a token that lasts the time limit. A card is each
    secret field and each fact as ``<SLUG>_<FIELD>``, as a step gets them."""
    service = get_service(manifest)
    if is_sign_in:
        row = await session.get(VaultSecret, secret_id)
        token = await Connection(service, row).get_access_token(min_ttl_seconds=TIME_LIMIT)
        return {service.slug.upper(): token}
    card = await service.get()
    values = {}
    for field in vars(service.fields).values():
        value = (card.secrets if field.is_secret else card.identity).get(field.name)
        if value:
            values[field.secret_name.upper()] = value
    return values


async def run_script(
    command: list[str], stdin: bytes, env: dict[str, str], *, failure: str
) -> bytes:
    """Run ``command`` in a new empty folder and a session of its own, with ``stdin`` and
    only the variables ``env``, and return its stdout. Stop its process group after
    ``TIME_LIMIT`` seconds or ``MAX_STDOUT`` bytes of stdout. A stop and an exit code
    that is not 0 raise ``FatalError``, whose message starts with ``failure``."""
    with tempfile.TemporaryDirectory() as folder:
        process = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=folder,
            env=env,
            start_new_session=True,
        )

        async def feed() -> None:
            # A script that does not read its stdin closes it.
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                process.stdin.write(stdin)
                await process.stdin.drain()
                process.stdin.close()

        async def read_stdout() -> bytes:
            stdout = b""
            while chunk := await process.stdout.read(64 * 1024):
                stdout += chunk
                if len(stdout) > MAX_STDOUT:
                    raise FatalError(
                        f"{failure} printed more than {MAX_STDOUT} bytes. Print one JSON "
                        "object with the keys position and events, and fewer items."
                    )
            return stdout

        try:
            async with asyncio.timeout(TIME_LIMIT):
                _, stdout, stderr = await asyncio.gather(
                    feed(), read_stdout(), process.stderr.read()
                )
                code = await process.wait()
        except TimeoutError as error:
            raise FatalError(
                f"{failure} ran longer than {TIME_LIMIT} seconds, so Druks stopped it."
            ) from error
        finally:
            # ast-grep-ignore: rule-2 -- None means that the process still runs.
            if process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                await process.wait()
    if code:
        end = stderr.decode(errors="replace")[-steps.STDERR_END :]
        raise FatalError(
            f"{failure} exited with the code {code}."
            + (f" The end of its stderr:\n{end}" if end else "")
        )
    return stdout


def read_answer(stdout: bytes, manifest: schemas.Watcher, *, failure: str) -> dict:
    """The answer of the script of ``manifest``: one JSON object with the keys
    ``position`` and ``events``, where each event is an object of fields that ``emits``
    names. Raise ``FatalError`` that starts with ``failure`` and gives the reasons."""
    fields = manifest.emits.fields
    forbid = ConfigDict(extra="forbid")
    event = create_model(
        manifest.emits.name, __config__=forbid, **{name: (Any, None) for name in fields}
    )
    answer = create_model(
        manifest.name,
        __config__=forbid,
        position=(Any, ...),
        events=(list[event], ...),
    )
    try:
        return answer.model_validate_json(stdout).model_dump(exclude_unset=True)
    except ValidationError as error:
        raise FatalError(
            f"{failure} printed an answer that does not fit: {steps.get_reasons(error)}. Print one "
            'JSON object such as {"position": "42", "events": [{...}]}, and write each other '
            f"line to stderr. The fields of 'emits' are: {', '.join(fields) or 'none'}."
        ) from error
