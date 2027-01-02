"""The move of this process to the release that someone installed."""

import asyncio
import logging

import psycopg
from sqlalchemy import make_url, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette import types
from starlette.datastructures import Headers, MutableHeaders

from druks import registry
from druks.agents.models import Agent
from druks.catalog import Catalog
from druks.catalog.exceptions import CatalogMissingError
from druks.catalog.models import RELEASE_CHANNEL, Installation
from druks.durable import engine
from druks.durable.exceptions import DefinitionError
from druks.settings import get_settings
from druks.worker import WorkerStatus

from .definitions import Definitions

logger = logging.getLogger(__name__)

# A notification says that there is a new release. A process that got none, because its
# connection was gone, finds the release after this time.
POLL_SECONDS = 30
RECONNECT_SECONDS = 1
HEADER = "X-Druks-Release"


class Pointer:
    """Which release this process runs. ``druks.registry`` holds the definitions of it, and
    this moves them. ``web`` needs none of a release but its id, and never goes where the
    worker cannot. ``generation`` counts the moves of the installation, so the process goes
    only forward."""

    def __init__(self) -> None:
        self.generation = 0
        # The generation that the agents and the schedules are of.
        self._converged = 0
        # The release that this process said that it cannot run.
        self._refused: str | None = None

    async def catch_up(self, generation: str | None) -> None:
        """Follow when ``generation``, which the other process named in its header, is a
        later one."""
        if generation and generation.isdecimal() and int(generation) > self.generation:
            await self.follow()

    async def follow(self) -> None:
        """Move to the current release of the installation, when that is a later one."""
        async with engine.step_session() as session:
            row = (
                await session.execute(select(Installation.current_release, Installation.generation))
            ).one_or_none()
            if row and row.generation > self.generation:
                definitions = await self._load(session, row.current_release)
                # Another call can move the process while this one reads.
                if definitions and row.generation > self.generation:
                    registry.set_definitions(definitions)
                    self.generation = row.generation
        if engine.is_worker() and self._converged < self.generation:
            generation = self.generation
            await converge()
            self._converged = generation

    async def _load(self, session: AsyncSession, release_id: str) -> registry.Definitions | None:
        """The definitions of the release, or None when the worker cannot run it. Only a
        start makes the tables and the pages of an App file, so a release with other App files
        waits for the next start of the worker."""
        is_web = registry.is_sealed()
        running = registry.get_definitions().release_id
        if is_web:
            # With no worker, the next one starts with the current release.
            worker = await WorkerStatus.read()
            running = worker and worker.release_id
        try:
            # A build of Druks describes a release before it runs it.
            catalog = await Catalog.of(session, release_id)
            if not running or catalog.has_same_app_files(await Catalog.of(session, running)):
                if is_web:
                    return registry.Definitions(release_id)
                return await Definitions.of(session, release_id)
            if is_web and not self.generation:
                # web started while the release waits for the next start of the worker.
                registry.set_definitions(registry.Definitions(running))
            reason = "An App file changed. Run `druks init-db`, then restart Druks."
        except (CatalogMissingError, DefinitionError) as error:
            reason = str(error)
        if self._refused != release_id:
            self._refused = release_id
            logger.warning("Druks does not run the release %s yet. %s", release_id, reason)
        return None

    async def listen(self) -> None:
        """Follow each release that someone installs, until the process ends."""
        url = make_url(get_settings().database_url.get_secret_value()).set(drivername="postgresql")
        while True:
            try:
                async with await psycopg.AsyncConnection.connect(
                    url.render_as_string(hide_password=False), autocommit=True
                ) as connection:
                    # It listens before it reads, so it misses no release in between.
                    await connection.execute(f"LISTEN {RELEASE_CHANNEL}")
                    while True:
                        await self.follow()
                        async for _ in connection.notifies(timeout=POLL_SECONDS, stop_after=1):
                            pass
            except Exception:
                logger.exception("Druks lost the connection that tells it of a new release")
                await asyncio.sleep(RECONNECT_SECONDS)


async def converge() -> None:
    """Bring the agents of the Agent files and the schedules to the release that the worker
    runs. Two calls at once do what one does."""
    async with engine.step_session() as session:
        await Agent.load_files(session)
    async with engine.step_session() as session:
        await engine.apply_schedules(session)


pointer = Pointer()


class ReleaseHeader:
    """Names the generation of the release that this process runs in each response. The worker
    reads the current release before it answers a request that names a later generation, and
    ``Forwarder`` does so before it relays an answer. So a person who saved a file sees it in
    the next answer.

    The class is pure ASGI, so that a stream passes through untouched."""

    def __init__(self, app: types.ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: types.Scope, receive: types.Receive, send: types.Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        # Only web calls the worker. What a client writes to web says nothing.
        if engine.is_worker():
            await pointer.catch_up(Headers(scope=scope).get(HEADER))

        async def send_with_release(message: types.Message) -> None:
            if message["type"] == "http.response.start":
                # An answer that web relays keeps the release of the worker.
                MutableHeaders(scope=message).setdefault(HEADER, str(pointer.generation))
            await send(message)

        await self.app(scope, receive, send_with_release)
