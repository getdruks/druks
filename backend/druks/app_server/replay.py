"""The operations of a workflow body in the app server: the saved ones come from the history,
and the first new one is the answer of the app server."""

import asyncio
import base64
import json
import logging
import pickle
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from functools import cache
from typing import NoReturn, get_type_hints

from pydantic import TypeAdapter
from sqlalchemy.ext.asyncio import AsyncSession

from druks import registry
from druks.durable import exceptions as durable_exceptions
from druks.durable.engine import step_session
from druks.harnesses.exceptions import HarnessError

from . import exceptions
from .calls import AppServerCall, current_route_call, to_json_value
from .errors import load_error
from .models import Receipt
from .schemas import StepCall

logger = logging.getLogger(__name__)


class Replay(AppServerCall):
    """One call of core for a run. Each operation of the body takes the next position.

    ``answer`` gets the first new operation, or the end of the body. An operation that
    gives the answer raises ``CancelledError``, so that the body does not go on past it."""

    def __init__(self, run_id: str, call: StepCall) -> None:
        super().__init__(
            run_id,
            account_id=call.account_id,
            overrides=call.first_overrides,
            agents=call.copies.agents,
        )
        self.call = call
        self.history = call.history
        self.position = 0
        self.answer: asyncio.Future[dict] = asyncio.get_running_loop().create_future()
        # The task of the new operation. The body can start it in a task of its own.
        self.operation_task: asyncio.Task | None = None

    def get_app(self) -> str | None:
        return registry.get_workflow(self.call.run.kind).app

    async def step(
        self, name: str, *, method: Callable, run: Callable[[], Awaitable], retries: int
    ):
        """Do the step ``name``: ``run`` calls its ``method``, whose return type reads a
        saved result."""
        position = self.position
        return_type = _get_return_type(method)
        if saved := self._take_position(f"step {name}"):
            if saved["op"] == "error":
                raise _load_error(saved["error"])
            text = json.dumps(saved["result"])
            return self.read_saved(position, lambda: return_type.validate_json(text))

        async with self._receipt_session() as session:
            receipt = await session.get(Receipt, (self.id, position))
        if receipt:
            if receipt.name != name:
                self._mismatch(position, expected=f"step {receipt.name}", found=f"step {name}")
            self.end("step", position=position, name=name, result=receipt.result)

        # The step ends this call, so the body reads no newer value.
        self.overrides = self.call.overrides
        try:
            result = await run()
        except durable_exceptions.FatalError as error:
            self._refuse_step(position, name, error, retryable=False, retries=retries)
        except Exception as error:
            logger.exception("The step %s failed.", name)
            self._refuse_step(position, name, error, retryable=True, retries=retries)
        try:
            text = return_type.dump_json(result, warnings=False)
            return_type.validate_json(text)
        except ValueError as error:
            unsaved = exceptions.StepResultError(
                f"The step {name} ran, and the app server cannot save its result as JSON and "
                f"read it back as its return type: {error}. Return plain values or a Pydantic "
                "model that fit the return type."
            )
            # Another try would repeat the writes of the step.
            self._refuse_step(position, name, unsaved, retryable=False, retries=retries)
        saved_result = json.loads(text)
        async with self._receipt_session() as session:
            session.add(Receipt(run_id=self.id, position=position, name=name, result=saved_result))
        self.end("step", position=position, name=name, result=saved_result)

    async def announce(self, topic: str, facts: dict, *, is_feed_only: bool) -> None:
        position = self.position
        if not self._take_position(f"announce {topic}"):
            self.end(
                "announce",
                position=position,
                topic=topic,
                facts=to_json_value(facts),
                is_feed_only=is_feed_only,
            )

    async def ask_core(
        self,
        op: str,
        name: str = "",
        prepare: Callable[[], Awaitable[dict]] | None = None,
        **fields: object,
    ):
        """Let core do the operation ``op``, and return its result. ``name`` says which
        one, such as the name of a gate. ``prepare`` gives more fields, and runs only for a
        new operation. A failure in core raises here."""
        position = self.position
        if saved := self._take_position(_describe({"op": op, "name": name})):
            if "error" in saved:
                raise load_error(name, saved["error"])
            return saved["result"]
        if prepare:
            fields |= await prepare()
        self.end(op, position=position, name=name, **to_json_value(fields))

    def read_saved(self, position: int, read: Callable[[], object]):
        """What ``read`` makes of the saved result at ``position``. A run goes on with the new
        code of its app, which can give the result another type. The run then ends, so that a
        retry does this operation again."""
        try:
            return read()
        except (ValueError, HarnessError) as error:
            self.end(
                "mismatch",
                position=position,
                expected=_describe(self.history[position]),
                unread=str(error),
            )

    def finish(self, result: object) -> NoReturn:
        """The body returned ``result``."""
        if self.operation_task:
            self._refuse_overlap()
        if self.position < len(self.history):
            self._mismatch(
                self.position, expected=_describe(self.history[self.position]), found="the end"
            )
        self._check_question("the end")
        self.end("done", result=to_json_value(result))

    def fail(
        self,
        error: str,
        *,
        code: str = "",
        broadcast_topic: str = "",
        broadcast_facts: object = None,
    ) -> NoReturn:
        """The run failed with ``error``. Core then sends the signal ``broadcast_topic``."""
        self.end(
            "failed",
            error=error,
            code=code,
            broadcast_topic=broadcast_topic,
            broadcast_facts=broadcast_facts or {},
        )

    def end(self, op: str, **fields: object) -> NoReturn:
        """Answer the call, unless it has an answer, and stop the body."""
        if not self.answer.done():
            self.answer.set_result({"op": op, **fields})
        raise asyncio.CancelledError

    def _take_position(self, operation: str) -> dict | None:
        """The saved form of the next operation of the body, or None for a new one."""
        if self.operation_task:
            self._refuse_overlap()
        position = self.position
        self.position += 1
        if position < len(self.history):
            saved = self.history[position]
            if _describe(saved) != operation:
                self._mismatch(position, expected=_describe(saved), found=operation)
            return saved
        self._check_question(operation)
        self.operation_task = asyncio.current_task()

    def _check_question(self, operation: str) -> None:
        """Do no other ``operation`` when core asks about the one that it does now."""
        if question := self.call.question:
            expected = _describe({"op": question.op, "name": question.name})
            if operation != expected:
                self._mismatch(len(self.history), expected=expected, found=operation)

    def _mismatch(self, position: int, *, expected: str, found: str) -> NoReturn:
        self.end("mismatch", position=position, expected=expected, found=found)

    def _refuse_overlap(self) -> NoReturn:
        self.fail(
            "The workflow went on before its last operation ended. The app server runs one "
            "operation at a time. Await each step before the next one, with no "
            "asyncio.gather()."
        )

    def _refuse_step(
        self, position: int, name: str, error: Exception, *, retryable: bool, retries: int
    ) -> NoReturn:
        self.end(
            "error",
            position=position,
            name=name,
            error=_dump_error(error),
            retryable=retryable,
            retries=retries,
        )

    @asynccontextmanager
    async def _receipt_session(self) -> AsyncIterator[AsyncSession]:
        # The body must not catch a failure of the receipts as an error of the step. The
        # call fails, and core calls again.
        try:
            async with step_session() as session:
                yield session
        except Exception as error:
            if not self.answer.done():
                self.answer.set_exception(error)
            raise asyncio.CancelledError from error


# The call that the running body answers. It is None in web, where DBOS keeps the history.
current_replay: ContextVar[Replay | None] = ContextVar("current_replay", default=None)


def get_app_server_call() -> AppServerCall | None:
    """The call that the app server answers now: a step or a route. None in web."""
    return current_replay.get() or current_route_call.get()


def get_core_refusal(type_: str, name: str, value: str) -> str | None:
    """Why core refused ``value``, a user or a file by its ``type_``, for the field ``name``
    that the step writes. The body asked core just before the step. None in web."""
    replay = current_replay.get()
    if replay and replay.history and replay.history[-1]["op"] == "values":
        for checked in replay.history[-1]["result"]:
            if (checked["type"], checked["name"], checked["value"]) == (type_, name, value):
                return checked["refusal"]


def check_runs_are_here() -> None:
    """Refuse a read of the runs in the app server. Only core has them."""
    if get_app_server_call():
        raise exceptions.NotInAppServerError(
            "The app server has no runs, so get_status(), get_statuses() and list_open() do not "
            "work there. A page shows a status with ui.SubjectStatus."
        )


def check_accounts_are_here(read: str) -> None:
    """Refuse ``read`` in the app server, because it needs each account or each sign-in of
    core. The app server has copies of those that core named, so its answer could be wrong."""
    if get_app_server_call():
        raise exceptions.NotInAppServerError(
            f"The app server has only the accounts and the sign-ins that a request names, so "
            f"{read} does not work there. Account.get_current() works, and so does a read of the "
            "user or the sign-in that a row holds."
        )


def check_contents_are_here() -> None:
    """Refuse to store, read or delete a file in the app server. Only core has the contents."""
    if get_app_server_call():
        raise exceptions.NotInAppServerError(
            "The app server has no content of a file, so File.save(), File.delete() and a read of "
            "a stored file do not work there. Let an instruction give the file as its output, "
            "and pass a stored file to an instruction."
        )


def name_call(record: logging.LogRecord) -> bool:
    """A log filter that drops nothing: a line that the app server writes during a call starts with
    the run and the position that core asked for, or with the route or the event."""
    call = ""
    if replay := current_replay.get():
        call = f"run {replay.id}, position {len(replay.history)}"
    elif route_call := current_route_call.get():
        call = str(route_call)
    if call:
        record.msg = f"[{call}] {record.getMessage()}"
        record.args = ()
    return True


def _describe(saved: dict) -> str:
    """An operation of the history, as text to compare and to show."""
    if saved["op"] == "announce":
        return f"announce {saved['topic']}"
    # A step that failed is in the history as its ``error``.
    op = "step" if saved["op"] == "error" else saved["op"]
    return f"{op} {saved['name']}".rstrip()


@cache
def _get_return_type(method: Callable) -> TypeAdapter:
    return TypeAdapter(get_type_hints(method, include_extras=True)["return"])


def _dump_error(error: Exception) -> str:
    try:
        saved = pickle.dumps(error)
        # Some errors save and do not load, such as httpx.HTTPStatusError.
        pickle.loads(saved)
    except Exception:  # noqa: BLE001 — an error of an app can fail here in any way
        saved = pickle.dumps(exceptions.StepFailedError(f"{type(error).__name__}: {error}"))
    return base64.b64encode(saved).decode()


def _load_error(saved: str) -> Exception:
    # The app server made it, and the signature of the call proves that it comes from core.
    return pickle.loads(base64.b64decode(saved))
