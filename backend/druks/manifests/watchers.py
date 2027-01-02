"""How a Watcher file polls its service. Each tick of its cron starts one run for each
vault row that it polls: each sign-in of the service that something listens to, or the
card of a service that people do not sign in to. A run reads the position of its vault
row in ``<kind>.watcher.read``, polls in ``<kind>.watcher.run``, and saves the new
position in ``<kind>.watcher.save``. To poll, it makes the client of the service, and it
calls the ``call`` of the file or the ``poll`` that the Python of ``run`` defines. Its body
then publishes the event of each new item."""

import asyncio
import copy
import functools
import logging
from collections.abc import Callable
from typing import ClassVar

from blinker import signal as event_signal
from dbos import error as dbos_error
from pydantic import ConfigDict, JsonValue, ValidationError, create_model
from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert

from druks import registry, signals
from druks.durable import FatalError
from druks.durable.engine import step_session
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.services import Connection, Service
from druks.services import exceptions as service_errors
from druks.services.constants import NO_SIGN_IN_CLIENT
from druks.workflows import Workflow, step

from . import constants, python_types, spec
from .datastructures import WatchedCard
from .exceptions import WatcherNotConnectedError
from .models import WatcherPosition
from .starts import BaseStart, EventDelivery

logger = logging.getLogger(__name__)


def is_taken(name: str) -> bool:
    """Whether something takes the event ``name``: the ``saves`` of a record, the
    ``onEvent`` of a workflow, or a Python subscriber."""
    return any(event_signal(name).receivers_for(name))


class PollStart(BaseStart):
    """One start of ``listener``, a watcher, on the sign-in or the card that it polls. An
    account that cannot use the watcher does not stop the other starts of the tick. Each other
    error stops the tick."""

    def __init__(
        self,
        listener: "type[WatcherWorkflow]",
        *,
        subject: dict,
        subject_key: str,
        account_id: str | None,
    ) -> None:
        super().__init__(listener, account_id=account_id)
        self.subject = subject
        self.key = subject_key

    def as_dict(self) -> dict:
        """The start as the checkpoint of a tick keeps it, which the class takes back: a tick
        knows its watcher, and a poll has no input."""
        return {
            "subject": self.subject,
            "subject_key": self.key,
            "account_id": self.account_id,
        }


class WatcherWorkflow(Workflow):
    """The workflow of a Watcher file. ``loader.declare_watcher`` makes one subclass for each
    file, which holds the file as ``watcher`` and the service that it polls."""

    abstract = True
    service: ClassVar[type[Service]]

    @classmethod
    def describe(cls) -> str:
        """The watcher, as an error names it."""
        return f"The watcher '{cls.watcher.name}'"

    @classmethod
    def make_start(
        cls, polled: Connection | WatchedCard, account_id: str | None = None
    ) -> PollStart:
        """The start of a run that polls ``polled``, as ``account_id`` or else as the default
        account."""
        return PollStart(
            cls, subject=polled.identity, subject_key=polled.key, account_id=account_id
        )

    @classmethod
    async def dispatch(cls) -> None:
        """Start one run for each sign-in that the watcher polls, as its owner, or one run
        on the card as the default account. DBOS records each start as a child of the
        tick, so a replay of the tick starts nothing again."""
        if cls.subject is Connection or cls.service.Authentication.has_key_or_sign_in():
            # A tick has no run, so the step runs on a bare instance, which holds nothing.
            starts = [PollStart(cls, **held) for held in await cls().list_starts()]
        else:
            starts = [cls.make_start(WatchedCard(id=cls.service.slug))]
        for start in starts:
            await start.try_run()
            if start.is_refused:
                logger.info("The tick of %s did not start a run: %s", cls.kind, start.reason)

    @step(name="watcher.tick")
    async def list_starts(self) -> list[dict]:
        """Poll the card once or each live sign-in that allows a file or app that takes
        the event. A replay uses the same subjects even if the card changes."""
        async with step_session() as session:
            if not await self.service.has_sign_in(session):
                return [self.make_start(WatchedCard(id=self.service.slug)).as_dict()]
            rows = await VaultSecret.list_connections(session, Audience.service(self.service.slug))

        savers, listeners = EventDelivery.find_takers(self.watcher.emits.name)
        takers = {app.name for app in savers} | {
            listener.get_file_name() for listener in listeners if listener.subject is Connection
        }
        return [
            self.make_start(Connection(self.service, row), row.account_id).as_dict()
            for row in rows
            # The grant of the service itself belongs to nobody.
            if row.account_id and takers.intersection(row.apps)
        ]

    async def get_polled(self) -> Connection | WatchedCard:
        """The subject of the run. ``FatalError`` when druks.toml turns its service off,
        or when its sign-in is deleted."""
        slug = self.watcher.watches
        if not registry.service_registry.get(slug):
            raise FatalError(
                f"{self.describe()} did not run: {service_errors.ServiceDisabledError(slug)}"
            )
        if self._subject["type"] == Connection.subject_type:
            if sign_in := await Connection.get_or_none(self._subject["id"]):
                return sign_in
            raise FatalError(
                f"{self.describe()} did not run: its sign-in is deleted. Sign in to {slug} again."
            )
        return WatchedCard(id=self._subject["id"])

    @step(name="watcher.read")
    async def read_position(self) -> dict:
        """The vault row of the run, its position, and the run that wrote it. No row of
        the watcher means the position null, and no run."""
        async with step_session() as session:
            subject = await self.get_polled()
            try:
                if subject.subject_type == Connection.subject_type:
                    secret_id = subject.id
                else:
                    secret_id = (await subject.service.get()).id
            except service_errors.ServiceNotConnectedError as error:
                raise WatcherNotConnectedError(f"{self.describe()} did not run: {error}") from error
            saved = await session.get(WatcherPosition, (self.watcher.name, secret_id))
        return {
            "secret_id": secret_id,
            "position": saved.position if saved else None,
            "run_id": saved.run_id if saved else None,
        }

    @step(name="watcher.run", retries=2)
    async def poll(self, position: JsonValue) -> dict | None:
        """Poll the client of the subject of the run with ``position`` and the ``with`` of
        the file, and return its answer, or None when the sign-in ended. A sign-in makes
        its client with ``get_client(connection)``, and a card with ``get_client()``. The
        file calls the client in ``call``, or the ``poll`` of ``run`` gets the client as its
        first argument. The client and its credentials stay in this step."""
        failure = self.describe()
        service = self.service
        try:
            async with step_session() as session:
                subject = await self.get_polled()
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
        except service_errors.SignedOutError:
            return
        except service_errors.OauthRefreshError as error:
            raise FatalError(f"{failure} did not run: {error}") from error
        call = self.make_call(client)
        try:
            async with asyncio.timeout(constants.TIME_LIMIT) as limit:
                # A poll can change the values that it gets. Each attempt gets copies, so a
                # retry gets the saved position and each sign-in the 'with' of the file.
                answer = await call(
                    copy.deepcopy(position), **copy.deepcopy(self.watcher.arguments)
                )
        except service_errors.SignedOutError:
            return
        except TimeoutError as error:
            # A client can raise a TimeoutError of its own, which DBOS tries again.
            if limit.expired():
                raise FatalError(
                    f"{failure} ran longer than {constants.TIME_LIMIT} seconds, so Druks "
                    "stopped it."
                ) from error
            raise
        except SystemExit as error:
            raise FatalError(
                f"{failure} raised SystemExit, which stops Druks. Raise an error to fail a poll."
            ) from error
        return read_answer(answer, self.watcher, failure=failure)

    def make_call(self, client) -> Callable:
        """What polls ``client``: its method that ``call`` names, or the ``poll`` that the code
        of ``run`` defines."""
        if not self.watcher.run:
            return getattr(client, self.watcher.call.partition(".")[2])
        # Each attempt runs the code in a new namespace, so no global of one poll stays
        # for the next. An error of the code names the file as its source.
        names = {}
        try:
            exec(compile(self.watcher.run, self.watcher.name, "exec"), names)
        # The code runs inside Druks, where an exit stops the server. No new try gives
        # another answer, so the error ends the step.
        except (Exception, SystemExit) as error:
            raise FatalError(
                f"{self.describe()} did not run: its code raised {type(error).__name__}: {error}. "
                "Correct the code of 'run', or install the package that it imports."
            ) from error
        return functools.partial(names["poll"], client)

    @step(name="watcher.save")
    async def save_position(self, read: dict, answer: dict) -> bool:
        """Save the position of ``answer`` over the position that ``read`` read. A run
        writes nothing when another run wrote the position after the read. Return whether
        the position is the one that this run wrote."""
        key = {"name": self.watcher.name, "secret_id": read["secret_id"]}
        written = {"position": answer["position"], "run_id": self.workflow_id}
        async with step_session() as session:
            if read["run_id"]:
                statement = (
                    update(WatcherPosition)
                    .where(
                        WatcherPosition.name == self.watcher.name,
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
            saved = await session.get(WatcherPosition, (self.watcher.name, read["secret_id"]))
        # The position goes with its vault row, so a deleted sign-in has none.
        return bool(saved) and saved.run_id == self.workflow_id

    async def run_multistep(self) -> int:
        """Poll once, and return how many events the run published. The body publishes
        after the position is saved, so a workflow that an event starts is a child of the
        run, and a replay starts none again. A subscriber that fails then fails the run
        with the position moved, and a retry of the run publishes the events again."""
        read = await self.read_position()
        try:
            answer = await self.poll(read["position"])
        except dbos_error.DBOSMaxStepRetriesExceeded as error:
            raise error.errors[-1] from error
        # The end of a sign-in is no failure of its watcher, and no later tick polls it.
        if not answer:
            return 0
        if not await self.save_position(read, answer):
            logger.info(
                "%s: another run wrote the position of %s since this run read it, so "
                "this run saves nothing and publishes nothing.",
                self.describe(),
                read["secret_id"],
            )
            return 0
        sign_in = {}
        if self._subject["type"] == Connection.subject_type:
            sign_in["sign_in"] = read["secret_id"]
        for item in answer["events"]:
            # A subscriber reads the session of the publish, as in a delivery.
            async with step_session():
                await signals.publish(self.watcher.emits.name, **item, **sign_in)
        return len(answer["events"])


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
        reasons = python_types.get_reasons(error)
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
