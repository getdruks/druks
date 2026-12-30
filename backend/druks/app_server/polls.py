"""The ``poll`` of a Watcher file in the app server. Core has the client of the service."""

import asyncio
import functools
import logging
from typing import NoReturn

from druks.durable.exceptions import FatalError
from druks.manifests import spec, watchers

from .errors import load_error
from .schemas import PollRequest

logger = logging.getLogger(__name__)


class PollClient:
    """Stands in for the client of the service. A call that has an answer gets it. The first
    one that has none ends the request, and core makes it."""

    def __init__(self, watcher: spec.Watcher, answers: list[dict]) -> None:
        self._watcher = watcher
        self._answers = answers
        self._position = 0
        self._end: asyncio.Future[dict] = asyncio.get_running_loop().create_future()

    def __getattr__(self, name: str) -> functools.partial:
        return functools.partial(self._call, name)

    async def _call(self, name: str, /, *args, **kwargs) -> object:
        if self._position == len(self._answers):
            try:
                arguments = watchers.to_strict_json({"args": args, "kwargs": kwargs})
            except (TypeError, ValueError) as error:
                self._refuse(
                    f"called {name} with a value that is not JSON: {error}. Pass plain values."
                )
            self._stop("call", name=name, **arguments)
        saved = self._answers[self._position]
        self._position += 1
        if saved["name"] != name:
            self._refuse_order(f"called {name}", saved)
        if "error" in saved:
            raise load_error(name, saved["error"])
        return saved["result"]

    def _check_end(self) -> None:
        """Refuse a poll that ends before it made each call of its last run."""
        if self._position < len(self._answers):
            self._refuse_order("ended", self._answers[self._position])

    def _refuse_order(self, found: str, saved: dict) -> NoReturn:
        self._refuse(
            f"{found} where it called {saved['name']} before. The app server runs poll again for "
            "each call of the client, so make poll call the same methods in the same order each "
            "time."
        )

    def _refuse(self, reason: str) -> NoReturn:
        error = f"The watcher '{self._watcher.name}' {reason}"
        self._stop("failed", error=error, retryable=False)

    def _stop(self, op: str, **fields: object) -> NoReturn:
        # A poll can make two calls at the same time. Core makes the first one.
        if not self._end.done():
            self._end.set_result({"op": op, **fields})
        raise asyncio.CancelledError


async def poll(watcher: spec.Watcher, request: PollRequest) -> dict:
    """Run the ``poll`` of ``watcher`` from its start, up to its next call of the client."""
    client = PollClient(watcher, request.answers)
    body = asyncio.create_task(_run(watcher, client, request))
    await asyncio.wait({body, client._end}, return_when=asyncio.FIRST_COMPLETED)
    if client._end.done():
        body.cancel()
        return client._end.result()
    return body.result()


async def _run(watcher: spec.Watcher, client: PollClient, request: PollRequest) -> dict:
    try:
        call = functools.partial(watchers.load_poll(watcher), client)
        answer = await watchers.run_poll(call, watcher, request.position)
        client._check_end()
        return {"op": "done", **answer}
    except FatalError as error:
        return {"op": "failed", "error": str(error), "retryable": False}
    except Exception as error:
        logger.exception("The poll of %s failed.", watcher.name)
        return {"op": "failed", "error": str(error), "retryable": True}
