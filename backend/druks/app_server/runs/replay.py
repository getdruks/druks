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
from typing import TYPE_CHECKING, NoReturn, get_type_hints

from pydantic import TypeAdapter, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from druks import registry
from druks.accounts.context import current_account_id
from druks.accounts.models import Account
from druks.app_server import exceptions
from druks.app_server.calls import AppServerCall, current_route_call, to_json_value
from druks.app_server.errors import load_error
from druks.app_server.models import Receipt
from druks.app_server.schemas import StepRequest
from druks.durable import exceptions as durable_exceptions
from druks.durable.engine import step_session
from druks.harnesses.exceptions import HarnessError

if TYPE_CHECKING:
    from druks.workflows import Workflow

logger = logging.getLogger(__name__)


class Replay(AppServerCall):
    """One call of core for a run. Each operation of the body takes the next position.

    ``answer`` gets the first new operation, or the end of the body. An operation that
    gives the answer raises ``CancelledError``, so that the body does not go on past it."""

    def __init__(self, run_id: str, request: StepRequest) -> None:
        super().__init__(
            run_id,
            account_id=request.account_id,
            overrides=request.first_overrides,
            agents=request.copies.agents,
        )
        self.request = request
        self.history = request.history
        self.position = 0
        self.answer: asyncio.Future[dict] = asyncio.get_running_loop().create_future()
        # The task of the new operation. The body can start it in a task of its own.
        self.operation_task: asyncio.Task | None = None

    def get_app_name(self) -> str | None:
        return registry.get_workflow(self.request.run.kind).app

    async def run_body(self, workflow: type["Workflow"], account: Account) -> None:
        """Run the body of ``workflow`` as ``account``, in a task of its own: the answer cancels
        it."""
        # druks.workflows imports this module.
        from druks.workflows import _bind_instance, current_workflow  # noqa: PLC0415

        current_replay.set(self)
        current_account_id.set(account.id)
        try:
            try:
                instance, run_kwargs = _bind_instance(
                    workflow,
                    subject=self.request.subject,
                    input_=self.request.input,
                    account=account,
                )
            except ValidationError as error:
                if not self.history:
                    raise
                # The code of the app changed since the start of the run.
                self._fail(
                    f"The new code of the workflow does not take the input of this run: {error} "
                    "A retry keeps this input, so start the workflow again."
                )
            instance._workflow_id = self.id
            current_workflow.set(instance)
            self._finish(await getattr(instance, workflow._body_method)(**run_kwargs))
        except durable_exceptions.FatalError as error:
            reason, topic, facts = str(error), error.broadcast_topic, {}
            try:
                facts = to_json_value(error.broadcast_facts)
            except Exception as facts_error:
                logger.exception("The facts of the signal %s are not JSON.", topic)
                reason = (
                    f"{reason} No subscriber hears {topic}: its facts are not JSON. {facts_error}"
                )
                topic = ""
            self._fail(reason, code=error.code, broadcast_topic=topic, broadcast_facts=facts)
        except (exceptions.OperationFailedError, HarnessError) as error:
            self._fail(str(error), code=error.code)
        except Exception as error:
            logger.exception("The run failed.")
            self._fail(str(error))
        except asyncio.CancelledError:
            # With an answer, this changes nothing. Without one, the body cancelled itself.
            self._fail("The workflow cancelled itself.")

    async def run_step(
        self,
        name: str,
        *,
        method: Callable,
        call_method: Callable[[], Awaitable],
        retries: int,
    ):
        """Do the step ``name``: ``call_method`` calls its ``method``, whose return type reads
        a saved result."""
        position = self.position
        return_type = _get_return_type(method)
        if saved := self._take_saved_operation(_describe_operation("step", name)):
            if saved["op"] == "error":
                raise _unpickle_error(saved["error"])
            text = json.dumps(saved["result"])
            return self._read_saved_result(position, lambda: return_type.validate_json(text))

        async with self._receipt_session() as session:
            receipt = await session.get(Receipt, (self.id, position))
        if receipt:
            if receipt.name != name:
                self._refuse_mismatch(
                    position,
                    expected=_describe_operation("step", receipt.name),
                    found=_describe_operation("step", name),
                )
            self._answer_and_stop("step", position=position, name=name, result=receipt.result)

        # The step ends this call, so the body reads no newer value.
        self.overrides = self.request.overrides
        try:
            result = await call_method()
        except durable_exceptions.FatalError as error:
            self._fail_step(position, name, error, is_retryable=False, retries=retries)
        except Exception as error:
            logger.exception("The step %s failed.", name)
            self._fail_step(position, name, error, is_retryable=True, retries=retries)
        try:
            text = return_type.dump_json(result, warnings=False)
            return_type.validate_json(text)
        except ValueError as error:
            result_error = exceptions.StepResultError(
                f"The step {name} ran, and the app server cannot save its result as JSON and "
                f"read it back as its return type: {error}. Return plain values or a Pydantic "
                "model that fit the return type."
            )
            # Another try would repeat the writes of the step.
            self._fail_step(position, name, result_error, is_retryable=False, retries=retries)
        saved_result = json.loads(text)
        async with self._receipt_session() as session:
            session.add(Receipt(run_id=self.id, position=position, name=name, result=saved_result))
        self._answer_and_stop("step", position=position, name=name, result=saved_result)

    async def announce(self, topic: str, facts: dict, *, is_feed_only: bool) -> None:
        position = self.position
        if not self._take_saved_operation(_describe_operation("announce", topic)):
            self._answer_and_stop(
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
        make_fields: Callable[[], Awaitable[dict]] | None = None,
        *,
        parse: Callable[[dict], object] | None = None,
        **fields: object,
    ):
        """Let core do the operation ``op``, and return its result. ``name`` says which
        one, such as the name of a gate. ``make_fields`` gives more fields, and runs only for a
        new operation. ``parse`` reads the result with the code of the app. A failure in core
        raises here."""
        position = self.position
        if saved := self._take_saved_operation(_describe_operation(op, name)):
            if "error" in saved:
                raise load_error(name, saved["error"])
            result = saved["result"]
            return self._read_saved_result(position, lambda: parse(result)) if parse else result
        if make_fields:
            fields |= await make_fields()
        self._answer_and_stop(op, position=position, name=name, **to_json_value(fields))

    def _read_saved_result(self, position: int, parse: Callable[[], object]):
        """What ``parse`` makes of the saved result at ``position``. A run goes on with the new
        code of its app, which can give the result another type. The run then ends, so that a
        retry does this operation again."""
        try:
            return parse()
        except (ValueError, HarnessError) as error:
            self._answer_and_stop(
                "mismatch",
                position=position,
                expected=_describe_saved_operation(self.history[position]),
                unread=str(error),
            )

    def _finish(self, result: object) -> NoReturn:
        """The body returned ``result``."""
        if self.operation_task:
            self._refuse_overlap()
        if self.position < len(self.history):
            self._refuse_mismatch(
                self.position,
                expected=_describe_saved_operation(self.history[self.position]),
                found="the end",
            )
        self._refuse_unasked("the end")
        self._answer_and_stop("done", result=to_json_value(result))

    def _fail(
        self,
        error: str,
        *,
        code: str = "",
        broadcast_topic: str = "",
        broadcast_facts: object = None,
    ) -> NoReturn:
        """The run failed with ``error``. Core then sends the signal ``broadcast_topic``."""
        self._answer_and_stop(
            "failed",
            error=error,
            code=code,
            broadcast_topic=broadcast_topic,
            broadcast_facts=broadcast_facts or {},
        )

    def _answer_and_stop(self, op: str, **fields: object) -> NoReturn:
        """Answer the call, unless it has an answer, and stop the body."""
        if not self.answer.done():
            self.answer.set_result({"op": op, **fields})
        raise asyncio.CancelledError

    def _take_saved_operation(self, description: str) -> dict | None:
        """The saved form of the next operation of the body, which ``description`` names, or None
        for a new one."""
        if self.operation_task:
            self._refuse_overlap()
        position = self.position
        self.position += 1
        if position < len(self.history):
            saved = self.history[position]
            expected = _describe_saved_operation(saved)
            if expected != description:
                self._refuse_mismatch(position, expected=expected, found=description)
            return saved
        self._refuse_unasked(description)
        self.operation_task = asyncio.current_task()

    def _refuse_unasked(self, description: str) -> None:
        """Do no other operation when core asks about the one that it does now."""
        if question := self.request.question:
            expected = _describe_operation(question.op, question.name)
            if description != expected:
                self._refuse_mismatch(len(self.history), expected=expected, found=description)

    def _refuse_mismatch(self, position: int, *, expected: str, found: str) -> NoReturn:
        self._answer_and_stop("mismatch", position=position, expected=expected, found=found)

    def _refuse_overlap(self) -> NoReturn:
        self._fail(
            "The workflow went on before its last operation ended. The app server runs one "
            "operation at a time. Await each step before the next one, with no "
            "asyncio.gather()."
        )

    def _fail_step(
        self, position: int, name: str, error: Exception, *, is_retryable: bool, retries: int
    ) -> NoReturn:
        self._answer_and_stop(
            "error",
            position=position,
            name=name,
            error=_pickle_error(error),
            retryable=is_retryable,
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


def get_core_refusal(type_: str, field_name: str, value: str) -> str | None:
    """Why core refused ``value``, a user or a file by its ``type_``, for the field
    ``field_name`` that the step writes. None in web. It reads only the last entry of the
    history, so the body must ask core directly before the step, as ``check_in_core`` does."""
    replay = current_replay.get()
    if replay and replay.history and replay.history[-1]["op"] == "values":
        for checked in replay.history[-1]["result"]:
            if (checked["type"], checked["name"], checked["value"]) == (type_, field_name, value):
                return checked["refusal"]


def _describe_operation(op: str, name: str) -> str:
    """An operation of the body, as text to compare and to show."""
    return f"{op} {name}".rstrip()


def _describe_saved_operation(operation: dict) -> str:
    """An operation of the history, as ``_describe_operation`` describes it."""
    if operation["op"] == "announce":
        return _describe_operation("announce", operation["topic"])
    # A step that failed is in the history as its ``error``.
    op = "step" if operation["op"] == "error" else operation["op"]
    return _describe_operation(op, operation["name"])


@cache
def _get_return_type(method: Callable) -> TypeAdapter:
    return TypeAdapter(get_type_hints(method, include_extras=True)["return"])


def _pickle_error(error: Exception) -> str:
    try:
        saved = pickle.dumps(error)
        # Some errors save and do not load, such as httpx.HTTPStatusError.
        pickle.loads(saved)
    except Exception:  # noqa: BLE001 — an error of an app can fail here in any way
        saved = pickle.dumps(exceptions.StepFailedError(f"{type(error).__name__}: {error}"))
    return base64.b64encode(saved).decode()


def _unpickle_error(saved: str) -> Exception:
    # The app server made it, and the signature of the call proves that it comes from core.
    return pickle.loads(base64.b64decode(saved))
