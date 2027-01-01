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
        self._used_answers = 0
        self._end: asyncio.Future[dict] = asyncio.get_running_loop().create_future()

    def __getattr__(self, name: str) -> functools.partial:
        return functools.partial(self._call_method, name)

    async def _call_method(self, method_name: str, /, *args, **kwargs) -> object:
        if self._used_answers == len(self._answers):
            try:
                arguments = watchers.to_strict_json({"args": args, "kwargs": kwargs})
            except (TypeError, ValueError) as error:
                self._fail_poll(
                    f"called {method_name} with a value that is not JSON: {error}. Pass "
                    "plain values."
                )
            self._end_request("call", name=method_name, **arguments)
        saved_answer = self._answers[self._used_answers]
        self._used_answers += 1
        if saved_answer["name"] != method_name:
            self._fail_for_other_order(f"called {method_name}", saved_answer)
        if "error" in saved_answer:
            raise load_error(method_name, saved_answer["error"])
        return saved_answer["result"]

    async def _run_poll(self, position: object) -> dict:
        """Run ``poll`` from its start with this client, and give its end."""
        try:
            call = functools.partial(watchers.load_poll(self._watcher), self)
            answer = await watchers.run_poll(call, self._watcher, position)
            # A poll can end before it made each call of its last run.
            if self._used_answers < len(self._answers):
                self._fail_for_other_order("ended", self._answers[self._used_answers])
            return {"op": "done", **answer}
        except FatalError as error:
            return {"op": "failed", "error": str(error), "retryable": False}
        except Exception as error:
            logger.exception("The poll of %s failed.", self._watcher.name)
            return {"op": "failed", "error": str(error), "retryable": True}

    def _fail_for_other_order(self, what_poll_did: str, saved_answer: dict) -> NoReturn:
        self._fail_poll(
            f"{what_poll_did} where it called {saved_answer['name']} before. The app server "
            "runs poll again for each call of the client, so make poll call the same methods in "
            "the same order each time."
        )

    def _fail_poll(self, reason: str) -> NoReturn:
        error = f"The watcher '{self._watcher.name}' {reason}"
        self._end_request("failed", error=error, retryable=False)

    def _end_request(self, op: str, **fields: object) -> NoReturn:
        # A poll can make two calls at the same time. Core makes the first one.
        if not self._end.done():
            self._end.set_result({"op": op, **fields})
        raise asyncio.CancelledError


async def answer_poll(watcher: spec.Watcher, request: PollRequest) -> dict:
    """Run the ``poll`` of ``watcher`` from its start, up to its next call of the client."""
    client = PollClient(watcher, request.answers)
    body = asyncio.create_task(client._run_poll(request.position))
    await asyncio.wait({body, client._end}, return_when=asyncio.FIRST_COMPLETED)
    if client._end.done():
        body.cancel()
        return client._end.result()
    return body.result()
