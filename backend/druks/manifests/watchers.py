"""How a Watcher file polls its service. Each tick of its cron starts one run for each
vault row that it polls: each sign-in of the service that something listens to, or the
card of a service that people do not sign in to. A run reads the position of its vault
row in ``<kind>.watcher.read``, polls in ``<kind>.watcher.run``, and saves the new
position in ``<kind>.watcher.save``. To poll, it makes the client of the service, and it
calls the ``call`` of the file or the ``poll`` that the Python of ``run`` defines. When Druks
has an app server, that Python runs there, and the client stays in core. Its body then publishes
the event of each new item."""

import asyncio
import copy
import functools
import inspect
import json
import logging
from collections.abc import Callable

from blinker import signal as event_signal
from dbos import error as dbos_error
from pydantic import ConfigDict, JsonValue, ValidationError, create_model
from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert

from druks import registry, signals
from druks.app_server.client import AppServerClient
from druks.app_server.errors import dump_error
from druks.app_server.exceptions import AppServerDownError, StepFailedError
from druks.durable import FatalError
from druks.durable.engine import step_session
from druks.exceptions import PermissionDenied
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.services import Connection, Service
from druks.services import exceptions as service_errors
from druks.services.constants import NO_SIGN_IN_CLIENT
from druks.workflows import Workflow, step

from . import constants, spec, steps
from .datastructures import WatchedCard
from .exceptions import WatcherNotConnectedError
from .models import WatcherPosition

logger = logging.getLogger(__name__)

_app_server: AppServerClient | None = None


def is_taken(name: str) -> bool:
    """Whether something takes the event ``name``: the ``saves`` of a record, the
    ``onEvent`` of a workflow, or a Python subscriber."""
    return any(event_signal(name).receivers_for(name))


def configure_app_server(app_server: AppServerClient | None) -> None:
    """Let ``app_server`` run the ``poll`` of each Watcher file. With None, it runs in this
    process."""
    global _app_server
    _app_server = app_server


def declare_body(manifest: spec.Watcher, service: type[Service]) -> dict[str, Callable]:
    """The ``dispatch``, the body and the ``@step`` methods of the ``Workflow`` class of
    the Watcher file ``manifest``, which polls ``service``."""
    card = WatchedCard(id=service.slug)
    card_start = {"subject": card.identity, "subject_key": card.key, "account_id": None}
    failure = f"The watcher '{manifest.name}'"

    async def tick(self: Workflow) -> list[dict]:
        """Poll the card once or each live sign-in that allows a file or app that takes
        the event. A replay uses the same subjects even if the card changes."""
        async with step_session() as session:
            if not await service.has_sign_in(session):
                return [card_start]
            rows = await VaultSecret.list_connections(session, Audience.service(service.slug))

        name = manifest.emits.name
        takers = {
            app.name
            for app in registry.app_registry.all()
            if name in steps.list_sign_in_events(app)
        } | {
            workflow.kind
            for workflow in registry.workflow_registry.all()
            if name in steps.list_sign_in_events(workflow)
        }
        starts = []
        for row in rows:
            # The grant of the service itself belongs to nobody.
            if row.account_id and takers.intersection(row.apps):
                sign_in = Connection(service, row)
                starts.append(
                    {
                        "subject": sign_in.identity,
                        "subject_key": sign_in.key,
                        "account_id": sign_in.account_id,
                    }
                )
        return starts

    async def dispatch(cls: type[Workflow]) -> None:
        """Start one run for each sign-in that the watcher polls, as its owner, or one run
        on the card as the default account. DBOS records each start as a child of the
        tick, so a replay of the tick starts nothing again."""
        if cls.subject is Connection or service.Authentication.has_key_or_sign_in():
            # A tick has no run, so the step runs on a bare instance, which holds nothing.
            starts = await getattr(cls(), "watcher.tick")()
        else:
            starts = [card_start]
        for start in starts:
            # One refused account does not stop the other starts.
            try:
                await cls._start({}, **start)
            except PermissionDenied as error:
                logger.info("The tick of %s did not start a run: %s", cls.kind, error)

    async def get_subject(self: Workflow) -> Connection | WatchedCard:
        """The subject of the run. ``FatalError`` when druks.toml turns its service off,
        or when its sign-in is deleted."""
        if not registry.service_registry.get(manifest.watches):
            raise FatalError(
                f"{failure} did not run: {service_errors.ServiceDisabledError(manifest.watches)}"
            )
        if self._subject["type"] == Connection.subject_type:
            if sign_in := await Connection.get_or_none(self._subject["id"]):
                return sign_in
            raise FatalError(
                f"{failure} did not run: its sign-in is deleted. "
                f"Sign in to {manifest.watches} again."
            )
        return WatchedCard(id=self._subject["id"])

    async def read(self: Workflow) -> dict:
        """The vault row of the run, its position, and the run that wrote it. No row of
        the watcher means the position null, and no run."""
        async with step_session() as session:
            subject = await get_subject(self)
            try:
                if subject.subject_type == Connection.subject_type:
                    secret_id = subject.id
                else:
                    secret_id = (await subject.service.get()).id
            except service_errors.ServiceNotConnectedError as error:
                raise WatcherNotConnectedError(f"{failure} did not run: {error}") from error
            saved = await session.get(WatcherPosition, (manifest.name, secret_id))
        return {
            "secret_id": secret_id,
            "position": saved.position if saved else None,
            "run_id": saved.run_id if saved else None,
        }

    async def poll(self: Workflow, position: JsonValue) -> dict:
        """Poll the client of the subject of the run with ``position`` and the ``with`` of
        the file, and return its answer. A sign-in makes its client with
        ``get_client(connection)``, and a card with ``get_client()``. The file calls the
        client in ``call``, or the ``poll`` of ``run`` gets the client as its first
        argument. The client and its credentials stay in this step."""
        try:
            async with step_session() as session:
                subject = await get_subject(self)
                if subject.subject_type == Connection.subject_type:
                    if not await service.has_sign_in(session):
                        raise service_errors.ServiceNotConnectedError(
                            service.slug, NO_SIGN_IN_CLIENT.format(title=service.title)
                        )
                    client = await service.get_client(subject)
                else:
                    client = await service.get_client()
        except service_errors.ServiceNotConnectedError as error:
            raise WatcherNotConnectedError(f"{failure} did not run: {error}") from error
        except service_errors.OauthRefreshError as error:
            raise FatalError(f"{failure} did not run: {error}") from error
        if not manifest.run:
            call = getattr(client, manifest.call.partition(".")[2])
        elif _app_server:
            call = functools.partial(poll_in_app_server, _app_server, manifest, client)
        else:
            call = functools.partial(load_poll(manifest), client)
        return await run_poll(call, manifest, position)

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
        # The position goes with its vault row, so a deleted sign-in has none.
        return bool(saved) and saved.run_id == self.workflow_id

    async def run_multistep(self: Workflow) -> int:
        """Poll once, and return how many events the run published. The body publishes
        after the position is saved, so a workflow that an event starts is a child of the
        run, and a replay starts none again. A subscriber that fails then fails the run
        with the position moved, and a retry of the run publishes the events again."""
        read = await getattr(self, "watcher.read")()
        try:
            answer = await getattr(self, "watcher.run")(read["position"])
        except dbos_error.DBOSMaxStepRetriesExceeded as error:
            raise error.errors[-1] from error
        if not await getattr(self, "watcher.save")(read, answer):
            logger.info(
                "%s: another run wrote the position of %s since this run read it, so "
                "this run saves nothing and publishes nothing.",
                failure,
                read["secret_id"],
            )
            return 0
        sign_in = {}
        if self._subject["type"] == Connection.subject_type:
            sign_in["sign_in"] = read["secret_id"]
        for item in answer["events"]:
            # A subscriber reads the session of the publish, as in a delivery.
            async with step_session():
                await signals.publish(manifest.emits.name, **item, **sign_in)
        return len(answer["events"])

    # A step is the attribute ``watcher.<name>``, so this name is the name of no step.
    return {
        "watcher.tick": step(tick),
        "watcher.read": step(read),
        "watcher.run": step(poll, retries=2),
        "watcher.save": step(save),
        "dispatch": classmethod(dispatch),
        "run_multistep": run_multistep,
    }


def load_poll(manifest: spec.Watcher) -> Callable:
    """The function ``poll`` that the Python of ``run`` defines."""
    # Each attempt runs the code in a new namespace, so no global of one poll stays for the
    # next. An error of the code names the file as its source.
    names = {}
    try:
        exec(compile(manifest.run, manifest.name, "exec"), names)
    # The code runs inside Druks, where an exit stops the server. No new try gives another
    # answer, so the error ends the step.
    except (Exception, SystemExit) as error:
        raise FatalError(
            f"The watcher '{manifest.name}' did not run: its code raised "
            f"{type(error).__name__}: {error}. Correct the code of 'run', or install the "
            "package that it imports."
        ) from error
    return names["poll"]


async def run_poll(call: Callable, manifest: spec.Watcher, position: JsonValue) -> dict:
    """What ``call`` answers for ``position`` and the ``with`` of the file, as ``read_answer``
    gives it."""
    failure = f"The watcher '{manifest.name}'"
    try:
        async with asyncio.timeout(constants.TIME_LIMIT) as limit:
            # A poll can change the values that it gets. Each attempt gets copies, so a retry
            # gets the saved position and each sign-in the 'with' of the file.
            answer = await call(copy.deepcopy(position), **copy.deepcopy(manifest.arguments))
    except TimeoutError as error:
        # A client can raise a TimeoutError of its own, which DBOS tries again.
        if limit.expired():
            raise FatalError(
                f"{failure} ran longer than {constants.TIME_LIMIT} seconds, so Druks stopped it."
            ) from error
        raise
    except SystemExit as error:
        raise FatalError(
            f"{failure} raised SystemExit, which stops Druks. Raise an error to fail a poll."
        ) from error
    return read_answer(answer, manifest, failure=failure)


async def poll_in_app_server(
    app_server: AppServerClient,
    manifest: spec.Watcher,
    client: object,
    position: JsonValue,
    **_arguments,
) -> tuple:
    """The pair that the ``poll`` of the file gives in ``app_server``, which has the ``with`` of the
    file too. The app server runs ``poll`` from its start for each call of the client that it makes,
    with the answers to the calls before it. ``client`` and its credentials stay here."""
    failure = f"The watcher '{manifest.name}'"
    answers = []
    while True:
        try:
            answer = await app_server.poll(manifest.name, position, answers)
        except AppServerDownError as error:
            raise AppServerDownError(
                f"{failure} did not run: the app server does not answer: {error}"
            ) from error
        match answer["op"]:
            case "done":
                return answer["position"], answer["events"]
            case "failed" if answer["retryable"]:
                raise StepFailedError(answer["error"])
            case "failed":
                raise FatalError(answer["error"])
        answers.append(await call_client(client, answer, failure))


async def call_client(client: object, asked: dict, failure: str) -> dict:
    """Make the call ``asked`` of the ``poll`` in the app server, and give its ``result`` or its
    ``error``."""
    name = asked["name"]
    method = None if name.startswith("_") else getattr(client, name, None)
    if not inspect.iscoroutinefunction(method):
        raise FatalError(
            f"{failure} called {name}, which is no async method of its client. In the app server, "
            "poll can only await a method of the client."
        )
    # A library sends the credential to each address that it gets, and it can read a file of
    # web. Druks's own methods do neither.
    if not method.__module__.startswith("druks."):
        raise FatalError(
            f"{failure} called {name}, which its client has from a library. In the app server, "
            "poll can only await a method that Druks defines on the client."
        )
    # HTTPX sends a key in a header of its own to the host that a redirect names.
    if "follow_redirects" in asked["kwargs"]:
        raise FatalError(
            f"{failure} called {name} with follow_redirects. In the app server, poll cannot follow "
            "a redirect, because it can lead to another host. Remove follow_redirects."
        )
    try:
        result = await method(*asked["args"], **asked["kwargs"])
    except Exception as error:  # noqa: BLE001 -- poll gets each error of the client
        return {"name": name, "error": dump_error(error)}
    try:
        return {"name": name, "result": to_strict_json(result)}
    except (TypeError, ValueError) as error:
        raise FatalError(
            f"{failure} called {name}, and its answer cannot go to the app server as JSON: "
            f"{error}. Call a method that gives plain values."
        ) from error


def to_strict_json(value: object) -> JsonValue:
    """``value`` after its way through JSON. A tuple becomes a list. Raises for a value that
    JSON does not have, such as a time, because the other side would get a text."""
    return json.loads(json.dumps(value, allow_nan=False))


def read_answer(answer: tuple, manifest: spec.Watcher, *, failure: str) -> dict:
    """The answer of the watcher ``manifest`` as an object with the keys ``position`` and
    ``events``. A call and a poll give a pair: the position and the items. The position
    stays as they gave it. An item drops a key that ``emits`` does not name, and a time or
    an amount in an item becomes text. Raise ``FatalError`` that starts with ``failure``
    and gives the reasons."""
    event = create_model(
        manifest.emits.name,
        __config__=ConfigDict(extra="ignore"),
        **dict.fromkeys(manifest.emits.field_names, (object, None)),
    )
    shape = create_model(manifest.name, position=(JsonValue, ...), events=(list[event], ...))
    try:
        position, events = answer
        checked = shape.model_validate({"position": position, "events": events})
        return checked.model_dump(mode="json", exclude_unset=True)
    except ValidationError as error:
        reasons = steps.get_reasons(error)
    # An answer can be no pair, and pydantic finds a value with no JSON form only when it
    # writes the answer.
    except (TypeError, ValueError) as error:
        reasons = str(error)
    polled = manifest.call or "poll"
    raise FatalError(
        f"{failure} got an answer from {polled} that does not fit: {reasons}. Make {polled} "
        "return a pair: a position that is JSON, and a list of objects whose values become "
        "JSON."
    )
