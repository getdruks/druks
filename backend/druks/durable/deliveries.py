"""The queue of the signals that a request published, and the workflow that runs their
subscribers in the worker. ``druks.signals.publish`` decides what enters it."""

import asyncio
import logging
from contextvars import Context

from dbos import EnqueueOptions, WorkflowSerializationFormat
from opentelemetry import context as trace_context
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from uuid_utils import uuid7

from druks import signals
from druks.accounts import context as accounts_context
from druks.chat.exceptions import StartConfirmationRequired
from druks.durable import constants, engine
from druks.durable.dbos_state import workflow_status
from druks.durable.engine import bound_session, enqueue_in_transaction
from druks.exceptions import PermissionDenied
from druks.locks import lock

logger = logging.getLogger(__name__)

# The name in ``session.info`` of the signals that the request of the session published.
_REQUEST = "signals"


class _RequestSignals:
    """The signals that one request published. The queue keeps those of one ``request`` in
    the order of their ids."""

    def __init__(self, request: str) -> None:
        self.request = request
        self._count = 0

    def mint_id(self) -> str:
        # DBOS orders the signals of one millisecond by the text of their ids.
        self._count += 1
        return f"{constants.DELIVER_SIGNAL_WORKFLOW}:{self.request}:{self._count:04}"


def name_request(session: AsyncSession, request: str) -> None:
    """Name the request of ``session``, so that the same request, when it comes again,
    publishes its signals under the same ids. The queue then takes none of them again."""
    session.info[_REQUEST] = _RequestSignals(request)


async def enqueue(session: AsyncSession, name: str, published: dict) -> None:
    """Put the signal in the queue, in the transaction of ``session``."""
    # The request of a chat's agent can ask its person for a start. The worker cannot.
    if accounts_context.current_conversation_id.get() or accounts_context.current_key_scope.get():
        # The files of the apps import this module.
        from druks.manifests.steps import require_event_confirmation  # noqa: PLC0415

        await require_event_confirmation(session, name, published)
    request = session.info.setdefault(_REQUEST, _RequestSignals(str(uuid7())))
    options: EnqueueOptions = {
        "workflow_name": constants.DELIVER_SIGNAL_WORKFLOW,
        "queue_name": constants.SIGNALS_QUEUE,
        "workflow_id": request.mint_id(),
        "queue_partition_key": request.request,
        # JSON in the row, where DBOS would pickle the values.
        "serialization_type": WorkflowSerializationFormat.PORTABLE,
        # The subscribers go on in the trace of the request.
        "otel_context": trace_context.get_current(),
    }
    await enqueue_in_transaction(session, options, name, published, accounts_context.get_origin())


async def send_failed_again(session: AsyncSession, request: str) -> bool:
    """Run each signal of ``request`` again whose last try failed, and say whether there was
    one. DBOS runs no workflow again that ended in ``ERROR``. So the signal runs as a fork, a
    new workflow with the same values. The fork has five tries of its own, and when it fails
    too, the next call forks that one."""
    fork = workflow_status.alias()
    failed = (
        select(workflow_status.c.workflow_uuid)
        .where(
            workflow_status.c.status == "ERROR",
            workflow_status.c.queue_name == constants.SIGNALS_QUEUE,
            workflow_status.c.queue_partition_key == request,
            ~select(fork.c.workflow_uuid)
            .where(fork.c.forked_from == workflow_status.c.workflow_uuid)
            .exists(),
        )
        .order_by(workflow_status.c.created_at, workflow_status.c.workflow_uuid)
    )
    if not (await session.scalars(failed)).first():
        return False
    # The provider can send the delivery twice at the same time.
    async with lock(f"signals:{request}"):
        for failed_id in (await session.scalars(failed)).all():
            await engine.fork_workflow(
                failed_id, 1, queue_name=constants.SIGNALS_QUEUE, queue_partition_key=request
            )
    return True


async def deliver(name: str, published: dict, origin: dict) -> None:
    """Run the subscribers of the signal once, as a request would: in one transaction, which
    commits what they wrote and what they started together, or nothing of it. ``origin`` is
    the request that published it. A refused start ends the signal, because the next try gets
    the same answer. Only a request can ask a person to confirm a start, so a start that needs
    it here is a mistake of the code that published the signal."""
    token = signals.is_delivering.set(True)
    try:
        with accounts_context.follow_origin(origin):
            async with bound_session():
                await signals.send(name, published)
    except PermissionDenied as error:
        logger.info("signal refused: %s: %s", name, error)
    except StartConfirmationRequired as error:
        logger.error(
            "signal refused: %s: a subscriber starts the workflow %s, and no person confirmed "
            "it in the chat. Call require_start_confirmation() of the workflow in the request, "
            "before it publishes the signal.",
            name,
            error.workflow,
        )
    finally:
        signals.is_delivering.reset(token)


@engine.workflow(name=constants.DELIVER_SIGNAL_WORKFLOW)
async def deliver_signal(name: str, published: dict, origin: dict) -> None:
    """Deliver the signal, and try again while a subscriber raises. The next signal of the
    request waits for this one.

    The subscribers run in a context of their own, where DBOS sees no workflow. A start, a
    task and a message then enter their queues in the transaction of the try, as in a
    request. In the body of a workflow DBOS would start a run before that transaction
    commits, and would keep it when the transaction rolls back. It would also record what a
    subscriber does as steps, and a replay after a restart fails on steps that differ."""
    for attempt in range(1, constants.SIGNAL_ATTEMPTS + 1):
        context = Context()
        context.run(trace_context.attach, trace_context.get_current())
        try:
            await asyncio.create_task(deliver(name, published, origin), context=context)
            return
        except Exception:
            workflow_id = engine.get_workflow_id()
            if attempt == constants.SIGNAL_ATTEMPTS:
                logger.exception("signal failed for good: %s (%s)", name, workflow_id)
                raise
            logger.warning(
                "signal failed, try %s: %s (%s)", attempt, name, workflow_id, exc_info=True
            )
        await engine.sleep(constants.SIGNAL_RETRY_SECONDS * 2 ** (attempt - 1))
