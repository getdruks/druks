import asyncio
import copy
import functools
import logging
from collections.abc import Callable
from typing import ClassVar

from dbos import error as dbos_error
from pydantic import ConfigDict, JsonValue, ValidationError, create_model
from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert

from druks import registry, signals
from druks.durable import FatalError
from druks.durable.engine import step_session
from druks.exceptions import PermissionDenied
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
from .starts import EventDelivery

logger = logging.getLogger(__name__)


class WatcherWorkflow(Workflow):
    """``loader.declare_watcher`` makes one subclass for each Watcher file."""

    abstract = True
    service: ClassVar[type[Service]]

    @classmethod
    def describe(cls) -> str:
        return f"The watcher '{cls.watcher.name}'"

    @classmethod
    def make_start(cls, polled: Connection | WatchedCard, account_id: str | None = None) -> dict:
        # The checkpoint of a tick keeps this, so it holds plain values.
        return {
            "subject": polled.identity,
            "subject_key": polled.key,
            "account_id": account_id,
        }

    @classmethod
    async def dispatch(cls) -> None:
        # A service that nobody signs in to has only its card to poll, so the tick lists
        # nothing and takes no checkpoint.
        if cls.subject is Connection or cls.service.Authentication.has_key_or_sign_in():
            # A tick has no run, so the step runs on a bare instance, which holds nothing.
            starts = await cls().list_starts()
        else:
            starts = [cls.make_start(WatchedCard(id=cls.service.slug))]
        for start in starts:
            # An account that cannot use the watcher does not stop the other starts.
            try:
                await cls._start({}, **start)
            except PermissionDenied as error:
                logger.info("The tick of %s did not start a run: %s", cls.kind, error)

    # Runs in flight hold the names of the checkpoints, their order and their stored values,
    # and a new version of Druks replays them on its own code.
    @step(name="watcher.tick")
    async def list_starts(self) -> list[dict]:
        async with step_session() as session:
            # Read in the step, so that a replay polls the same subjects after the card
            # changes.
            if not await self.service.has_sign_in(session):
                return [self.make_start(WatchedCard(id=self.service.slug))]
            rows = await VaultSecret.list_connections(session, Audience.service(self.service.slug))

        savers, listeners = EventDelivery.list_takers(self.watcher.emits.name)
        takers = {app.name for app in savers} | {
            listener.get_file_name() for listener in listeners if listener.subject is Connection
        }
        return [
            self.make_start(Connection(self.service, row), row.account_id)
            for row in rows
            # The grant of the service itself belongs to nobody.
            if row.account_id and takers.intersection(row.apps)
        ]

    async def get_polled(self) -> Connection | WatchedCard:
        """Raises ``FatalError`` when druks.toml turns the service off, or when the sign-in is
        deleted."""
        slug = self.watcher.watches
        if not registry.service_registry.get(slug):
            raise FatalError(
                f"{self.describe()} did not run: {service_errors.ServiceDisabledError(slug)}"
            )
        if self._subject["type"] != Connection.subject_type:
            return WatchedCard(id=self._subject["id"])
        if sign_in := await Connection.get_or_none(self._subject["id"]):
            return sign_in
        raise FatalError(
            f"{self.describe()} did not run: its sign-in is deleted. Sign in to {slug} again."
        )

    @step(name="watcher.read")
    async def read_position(self) -> dict:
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
        """The answer of the poll, or None when the sign-in ended."""
        failure = self.describe()
        service = self.service
        # The client and its credentials stay in this step, whose checkpoint keeps only the
        # answer.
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
        """Whether the saved position is the one that this run wrote. A run writes nothing
        when another run wrote the position after ``read``."""
        key = {"name": self.watcher.name, "secret_id": read["secret_id"]}
        written = {"position": answer["position"], "run_id": self.workflow_id}
        async with step_session() as session:
            # One statement checks and writes, so no other run can write between the two.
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
            if await session.scalar(statement.returning(WatcherPosition.name)):
                return True
            # A step that runs again after its commit finds the position that it wrote.
            saved = await session.get(WatcherPosition, (self.watcher.name, read["secret_id"]))
        # The position goes with its vault row, so a deleted sign-in has none.
        return bool(saved) and saved.run_id == self.workflow_id

    async def run_multistep(self) -> int:
        """Poll once, and return how many events the run published."""
        read = await self.read_position()
        try:
            answer = await self.poll(read["position"])
        except dbos_error.DBOSMaxStepRetriesExceeded as error:
            # DBOS tries the poll again on each failure, and keeps them. The last one says
            # why the poll failed.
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
        # The body publishes, not a step, so a run that an event starts is a child of this
        # run, and a replay starts none again. The position is saved first: of two runs that
        # read one position, only one publishes.
        for item in answer["events"]:
            # A subscriber reads the session of the publish, as in a delivery.
            async with step_session() as session:
                await signals.publish(session, self.watcher.emits.name, **item, **sign_in)
        return len(answer["events"])


def read_answer(answer: tuple, manifest: spec.Watcher, *, failure: str) -> dict:
    """``answer``, a pair of a position and a list of items, as the JSON
    ``{"position": ..., "events": [...]}``. An item drops each key that ``emits`` does not
    name. Raises ``FatalError``, whose message starts with ``failure``."""
    event = create_model(
        manifest.emits.name,
        __config__=ConfigDict(extra="ignore"),
        **dict.fromkeys(manifest.emits.field_names, (object, None)),
    )
    shape = create_model(manifest.name, position=(JsonValue, ...), events=(list[event], ...))
    try:
        position, events = answer
        checked = shape.model_validate({"position": position, "events": events})
        # A key that an item lacks stays absent. As a null, it would empty that field of a
        # row that the item saves.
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
