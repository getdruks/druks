import asyncio
import logging
import socket
from contextlib import suppress
from typing import Self

import uvicorn
from pydantic import BaseModel, Field, ValidationError
from redis.exceptions import RedisError

from druks.catalog.reader import get_build
from druks.redis import get_client
from druks.registry import get_definitions

logger = logging.getLogger(__name__)

_KEY = "druks:worker"
# The key outlives two lost renewals, and a dead worker by half a minute at most.
_TTL_SECONDS = 30
_RENEW_SECONDS = 10


class WorkerStatus(BaseModel):
    """Where the worker stands and where it listens. ``web`` reads it from Redis before it
    forwards a request."""

    # ``starting``, ``live`` or ``stopping``. Only a live worker takes a request.
    state: str
    # Only ever what ``WorkerServer`` listens on. web sends the cookies and the tokens of its
    # clients there, so no other address may take its place.
    url: str = Field(pattern=r"^http://127\.0\.0\.1:\d+$")
    # A worker of another build can answer with other routes, so web refuses it.
    build: str
    # The release that the worker runs. web follows no release that the worker cannot run.
    release_id: str | None = None

    @classmethod
    async def read(cls) -> Self | None:
        """None when no worker wrote it, or when the worker died. What no worker of Druks
        writes counts as no worker."""
        held = await get_client().get(_KEY)
        try:
            return cls.model_validate_json(held) if held else None
        except ValidationError as error:
            logger.error("Druks ignores what is under %s in Redis: %s", _KEY, error)

    async def keep(self) -> None:
        """Write the status, and write it again before it ends, until a cancel."""
        while True:
            self.release_id = get_definitions().release_id
            try:
                await get_client().set(_KEY, self.model_dump_json(), ex=_TTL_SECONDS)
            except RedisError:
                logger.warning("the worker could not write its status to Redis", exc_info=True)
            await asyncio.sleep(_RENEW_SECONDS)


class WorkerServer(uvicorn.Server):
    """The HTTP server of ``druks worker``. It listens on the loopback, on a port that the
    kernel picks, and tells ``web`` where."""

    _keeping: asyncio.Task | None = None

    def __init__(self) -> None:
        super().__init__(
            uvicorn.Config(
                "druks.api.server:app",
                host="127.0.0.1",
                port=0,
                # web is the one client. It names the address and the scheme of the request
                # that it forwards, in place of what its own client said about them.
                forwarded_allow_ips="127.0.0.1",
                # web adds these two to each answer, and logs each request.
                server_header=False,
                date_header=False,
                access_log=False,
                # A browser keeps a live stream open, and the worker must not wait for it.
                timeout_graceful_shutdown=10,
            )
        )
        self._socket = self.config.bind_socket()

    def run(self, sockets: list[socket.socket] | None = None) -> None:
        with suppress(KeyboardInterrupt):
            super().run(sockets or [self._socket])

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        self._announce("starting")
        await super().startup(sockets)
        self._announce("live")

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        self._announce("stopping")
        await super().shutdown(sockets)

    def _announce(self, state: str) -> None:
        if self._keeping:
            self._keeping.cancel()
        host, port = self._socket.getsockname()
        status = WorkerStatus(state=state, url=f"http://{host}:{port}", build=get_build())
        self._keeping = asyncio.create_task(status.keep())
