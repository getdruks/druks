import inspect
import json
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from blinker import Signal, signal
from pydantic import TypeAdapter, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from druks.apps.exceptions import SignalNotJson, SignalValueRefused, SubscriberDeclarationError
from druks.registry import get_event, is_sealed

__all__ = ["subscribe"]

Subscriber = Callable[..., Awaitable[None]]

# It gets every signal, after the subscribers of the signal. The workflows of the files listen
# here, because each release names other events.
every_signal = Signal("Every signal.")

# True while each start follows an event: a subscriber runs, or a request starts the workflows
# that listen to the row that it added or changed. Workflow.start reads this, so that such a
# start is not a start by the person whose request made the event.
is_following_event: ContextVar[bool] = ContextVar("is_following_event", default=False)


@contextmanager
def following_event() -> Iterator[None]:
    """Each start inside follows an event."""
    token = is_following_event.set(True)
    try:
        yield
    finally:
        is_following_event.reset(token)


# True while the worker runs the subscribers of a queued signal. They see no workflow, as
# in a request, and this tells ``publish`` that the worker runs them.
is_delivering: ContextVar[bool] = ContextVar("is_delivering", default=False)


# Published so filters can match them, never handed to a body: the run row and its
# durable kind are the substrate's, and a subscriber reacts to the subject.
_ROUTING = frozenset({"run", "kind"})


def subscribe(name: str, **filters: Any) -> Callable[[Subscriber], Subscriber]:
    """Register an async subscriber for the named signal.

    ``filters`` are equality matches against the published kwargs; ``__``
    descends into dicts (``subject__type="build"``); a ``Gate`` class stands for
    its ``name``. ``workflow=Build`` narrows to that workflow and to the subject
    that workflow declares, handing the body that subject; ``subject=WorkItem``
    on its own narrows to any workflow about one. A subject class matches on the app
    that defines it and on its type, so the ``WorkItem`` of another app does not match. A
    non-matching publication skips the subscriber, so the body starts at the real work."""

    def register(fn: Subscriber) -> Subscriber:
        # Lazy import: druks.workflows imports this module.
        from druks.durable.datastructures import Subject
        from druks.models import StoredSubject
        from druks.workflows import Gate

        if asked_for_routing := sorted(_ROUTING & set(inspect.signature(fn).parameters)):
            raise SubscriberDeclarationError(
                f"{fn.__name__}() asks for {asked_for_routing} — filters match on those, "
                "bodies never receive them. Narrow with workflow=YourWorkflow and take "
                "the facts you react to."
            )
        workflow_class = filters.pop("workflow", None)
        subject_class = filters.pop("subject", None)
        if workflow_class and subject_class:
            raise SubscriberDeclarationError(
                f"{fn.__name__}() names both workflow= and subject= — "
                f"{workflow_class.__name__} already declares what its runs are about."
            )
        if workflow_class:
            if workflow_class.abstract:
                raise SubscriberDeclarationError(
                    f"{fn.__name__}() names workflow={workflow_class.__name__}, an abstract "
                    "base, which has no runs. Name one of its subclasses."
                )
            filters["kind"] = workflow_class.kind
            subject_class = workflow_class.subject
        if subject_class:
            if not (
                isinstance(subject_class, type)
                and issubclass(subject_class, Subject | StoredSubject)
            ):
                raise SubscriberDeclarationError(
                    f"{fn.__name__}() filters on subject={subject_class!r}, which is not a "
                    "Subject or StoredSubject subclass."
                )
            filters["subject__app"] = subject_class.subject_app
            filters["subject__type"] = subject_class.subject_type
        matches = {}
        for lookup, expected in filters.items():
            if isinstance(expected, type) and issubclass(expected, Gate):
                expected = expected.name
            matches[lookup] = expected

        async def receiver(_sender: Any, **published: Any) -> None:
            for lookup, expected in matches.items():
                value: Any = published
                for part in lookup.split("__"):
                    value = value.get(part) if isinstance(value, dict) else None
                if value != expected:
                    return
            delivered = {key: value for key, value in published.items() if key not in _ROUTING}
            if subject_class:
                subject = await subject_class.get_or_none(id=published["subject"]["id"])
                if not subject:
                    return
                delivered["subject"] = subject
            await fn(**delivered)

        # The Map page finds the app of a subscriber by its module.
        receiver.__module__ = fn.__module__
        # weak=False: ``receiver`` is a local closure nothing else references, so a
        # weak ref would drop it the moment registration returns.
        signal(name).connect(receiver, weak=False)
        return fn

    return register


async def publish(session: AsyncSession, name: str, /, **kwargs: Any) -> None:
    """Send the named signal: each of its subscribers gets ``kwargs``. They must be JSON, but
    for the field of an event class, which must fit the type that the class declares.

    Where the code runs decides how. In a workflow of the worker, which is the body or a step
    of a run, a task, a tick, or a subscriber of another signal, the subscribers run here, in
    turn, before this returns. An exception of a subscriber leaves this call, so a step that
    DBOS retries publishes again. Everywhere else, such as a request, the handler of a webhook
    or a command, the signal enters a queue in the transaction of ``session``, and this
    returns. The worker runs the subscribers after the commit, the signals of one request one
    at a time in the order of their publishes, and again when one raises. A rollback sends
    nothing. So a caller that commits a session of its own publishes in that one.

    Delivery is at-least-once in both, so subscribers must be idempotent."""
    # The durable package imports this module.
    from druks.durable import deliveries, engine

    types = _get_field_types(name)
    values = _read_fields(name, types, kwargs)
    try:
        encoded = {
            field: types[field].dump_python(value, mode="json", warnings=False)
            if field in types
            else value
            for field, value in values.items()
        }
        published = json.loads(json.dumps(encoded, allow_nan=False))
    except (TypeError, ValueError) as error:
        raise SignalNotJson(name, error) from error
    if engine.get_workflow_id() or is_delivering.get():
        await send(name, published)
    else:
        await deliveries.enqueue(session, name, published)


def _get_field_types(name: str) -> dict[str, TypeAdapter]:
    """The type of each field of the event, by its class. Another signal has no class, and
    ``web``, which holds no class, publishes only such signals: those of Druks itself."""
    event = None if is_sealed() else get_event(name)
    fields = event.model_fields if event else {}
    return {field: TypeAdapter(info.annotation) for field, info in fields.items()}


def _read_fields(name: str, types: dict[str, TypeAdapter], values: dict) -> dict:
    """``values`` with each field of the event as its type gives it: a time that JSON holds as
    text is a time again."""
    read = {}
    for field, value in values.items():
        if field in types:
            try:
                value = types[field].dump_python(types[field].validate_python(value))
            except ValidationError as error:
                reason = "; ".join(detail["msg"] for detail in error.errors())
                raise SignalValueRefused(name, field, reason) from error
        read[field] = value
    return read


async def send(name: str, published: dict) -> None:
    """Run each subscriber of the signal in turn. The name is the sender, so one receiver of
    many signals knows which one it got."""
    values = _read_fields(name, _get_field_types(name), published)
    with following_event():
        await signal(name).send_async(name, **values)
        await every_signal.send_async(name, **values)
