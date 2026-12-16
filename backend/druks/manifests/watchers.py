"""How a Watcher file polls its service. Each tick of its cron starts one run for each
vault row that it polls: each sign-in of the service that something listens to, or the
card of a service that people do not sign in to. A run reads the position of its vault
row in ``<kind>.watcher.read``, runs the script of the file as a process on the app
server in ``<kind>.watcher.run``, and saves the new position in
``<kind>.watcher.save``. Its body then publishes the event of each new item."""

import asyncio
import contextlib
import logging
import os
import signal
import tempfile
from collections.abc import Callable
from typing import Any

from blinker import signal as event_signal
from pydantic import ConfigDict, ValidationError, create_model
from pydantic_core import to_json
from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert

from druks import registry, signals
from druks.durable import FatalError
from druks.durable.engine import step_session
from druks.exceptions import PermissionDenied
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.services import Connection, Service
from druks.services.exceptions import (
    OauthRefreshError,
    ServiceDisabledError,
    ServiceNotConnectedError,
)
from druks.workflows import Workflow, step

from . import constants, spec, steps
from .datastructures import WatchedCard
from .models import WatcherPosition

logger = logging.getLogger(__name__)


def is_taken(name: str) -> bool:
    """Whether something takes the event ``name``: the ``saves`` of a record, the
    ``onEvent`` of a workflow, or a Python subscriber."""
    return any(event_signal(name).receivers_for(name))


def declare_body(manifest: spec.Watcher, service: type[Service]) -> dict[str, Callable]:
    """The ``dispatch``, the body and the ``@step`` methods of the ``Workflow`` class of
    the Watcher file ``manifest``, which polls ``service``."""
    is_sign_in = service.Authentication.has_sign_in()
    failure = f"The watcher '{manifest.name}'"

    async def tick(self: Workflow) -> list[dict]:
        """The sign-ins that the watcher polls, in the order of their creation, each with
        its id, how it shows itself and its account. The watcher polls a live sign-in
        that lists a Workflow file that takes the event, or an app with a workflow or a
        record that takes it. It starts nothing: ``dispatch`` starts each run in its body."""
        takers = {
            app.name
            for app in registry.app_registry.all()
            if app.has_app_file
            and any(
                record.saves and manifest.emits.name in record.saves.on_event
                for record in app.manifest.records
            )
        }
        for listener in registry.iter_workflows():
            workflow = vars(listener).get("manifest")
            is_taker = workflow and manifest.emits.name in workflow.runs.on_event
            if is_taker and listener.subject is Connection:
                takers.add(listener.app or listener.kind)
        async with step_session() as session:
            rows = await VaultSecret.list_connections(session, Audience.service(service.slug))
        return [
            {"id": row.id, "key": str(Connection(service, row)), "account": row.account_id}
            for row in rows
            # The grant of the service itself belongs to nobody.
            if row.account_id and takers & set(row.apps)
        ]

    async def dispatch(cls: type[Workflow]) -> None:
        """Start one run for each sign-in that the watcher polls, as its owner, or one run
        on the card as the default account. DBOS records each start as a child of the
        tick, so a replay of the tick starts nothing again."""
        polled = [{"id": service.slug, "key": service.slug, "account": None}]
        if is_sign_in:
            # A tick has no run, so the step runs on a bare instance, which holds nothing.
            polled = await getattr(cls(), "watcher.tick")()
        for subject in polled:
            # One refused account does not stop the other starts.
            try:
                await cls._start(
                    {},
                    subject={"type": cls.subject.subject_type, "id": subject["id"]},
                    subject_key=subject["key"],
                    account_id=subject["account"],
                )
            except PermissionDenied as error:
                logger.info("The tick of %s did not start a run: %s", cls.kind, error)

    async def get_subject(self: Workflow) -> Connection | WatchedCard:
        """The subject of the run. ``FatalError`` when druks.toml turns its service off,
        or when its sign-in is gone."""
        if not registry.service_registry.get(manifest.watches):
            raise FatalError(f"{failure} did not run: {ServiceDisabledError(manifest.watches)}")
        subject = await self.subject
        if not subject:
            raise FatalError(
                f"{failure} did not run: its sign-in is gone. Sign in to {manifest.watches} again."
            )
        return subject

    async def read(self: Workflow) -> dict:
        """The vault row of the run, its position, and the run that wrote it. No row of
        the watcher means the position null, and no run."""
        async with step_session() as session:
            subject = await get_subject(self)
            try:
                secret_id = subject.id if is_sign_in else (await subject.service.get()).id
            except ServiceNotConnectedError as error:
                raise FatalError(f"{failure} did not run: {error}") from error
            saved = await session.get(WatcherPosition, (manifest.name, secret_id))
        return {
            "secret_id": secret_id,
            "position": saved.position if saved else None,
            "run_id": saved.run_id if saved else None,
        }

    async def run(self: Workflow, position: Any) -> dict:
        """Run the script with ``position`` and the secrets of the subject of the run,
        and return its answer. A sign-in is the variable of the slug of its service in
        upper case, with a token for the ``access`` of the file that lasts the time limit.
        The secrets stay in this step."""
        try:
            async with step_session():
                subject = await get_subject(self)
                if is_sign_in:
                    token = await subject.get_access_token(
                        service.Authentication.get_client().get_scopes(manifest.access),
                        min_ttl_seconds=constants.TIME_LIMIT,
                    )
                    secrets = {service.slug.upper(): token}
                else:
                    secrets = await subject.get_secrets()
        except (ServiceNotConnectedError, OauthRefreshError) as error:
            raise FatalError(f"{failure} did not run: {error}") from error
        command = [constants.COMMANDS[manifest.shell or "bash"], "-c", manifest.run]
        stdout = await run_script(
            command,
            to_json({"position": position}),
            {"PATH": os.environ["PATH"], **secrets},
            failure=failure,
        )
        return read_answer(stdout, manifest, failure=failure)

    async def save(self: Workflow, read: dict, answer: dict) -> bool:
        """Save the position of ``answer`` over the position that ``read`` read. A run
        writes nothing when another run wrote the position after the read. Return whether
        the position is the one that this run wrote."""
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
            if (await session.execute(statement.returning(WatcherPosition.name))).first():
                return True
            # A step that runs again after its commit finds the position that it wrote.
            saved = await session.get(WatcherPosition, (manifest.name, read["secret_id"]))
        # The position goes with its vault row, so a sign-in that is gone has none.
        return bool(saved) and saved.run_id == self.workflow_id

    async def run_multistep(self: Workflow) -> int:
        """Poll once, and return how many events the run published. The body publishes
        after the position is saved, so a workflow that an event starts is a child of the
        run, and a replay starts none again. A subscriber that fails then fails the run
        with the position moved, and a retry of the run publishes the events again."""
        read = await getattr(self, "watcher.read")()
        answer = await getattr(self, "watcher.run")(read["position"])
        if not await getattr(self, "watcher.save")(read, answer):
            logger.info(
                "%s: another run wrote the position of %s since this run read it, so "
                "this run saves nothing and publishes nothing.",
                failure,
                read["secret_id"],
            )
            return 0
        sign_in = {"sign_in": read["secret_id"]} if is_sign_in else {}
        for item in answer["events"]:
            # A subscriber reads the session of the publish, as in a delivery.
            async with step_session():
                await signals.publish(manifest.emits.name, **item, **sign_in)
        return len(answer["events"])

    # A step is the attribute ``watcher.<name>``, so this name is the name of no step.
    return {
        "watcher.tick": step(tick),
        "watcher.read": step(read),
        "watcher.run": step(run),
        "watcher.save": step(save),
        "dispatch": classmethod(dispatch),
        "run_multistep": run_multistep,
    }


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
                if len(stdout) > constants.MAX_STDOUT:
                    raise FatalError(
                        f"{failure} printed more than {constants.MAX_STDOUT} bytes. Print one JSON "
                        "object with the keys position and events, and fewer items."
                    )
            return stdout

        try:
            async with asyncio.timeout(constants.TIME_LIMIT):
                _, stdout, stderr = await asyncio.gather(
                    feed(), read_stdout(), process.stderr.read()
                )
                code = await process.wait()
        except TimeoutError as error:
            raise FatalError(
                f"{failure} ran longer than {constants.TIME_LIMIT} seconds, so Druks stopped it."
            ) from error
        finally:
            # ast-grep-ignore: rule-2 -- None means that the process still runs.
            if process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                await process.wait()
    if code:
        end = stderr.decode(errors="replace")[-constants.STDERR_END :]
        raise FatalError(
            f"{failure} exited with the code {code}."
            + (f" The end of its stderr:\n{end}" if end else "")
        )
    return stdout


def read_answer(stdout: bytes, manifest: spec.Watcher, *, failure: str) -> dict:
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
