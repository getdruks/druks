import inspect
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from blinker import signal

from druks.apps.exceptions import SubscriberDeclarationError

__all__ = ["subscribe"]

Subscriber = Callable[..., Awaitable[None]]

# True while each start follows an event. A subscriber runs in the request that published
# its event, and a workflow that listens to a row starts in the request that added or
# changed the row. Workflow.start reads this, so that such a start is not a start by the
# person of that request.
is_following_event: ContextVar[bool] = ContextVar("is_following_event", default=False)


@contextmanager
def following_event() -> Iterator[None]:
    """Each start inside follows an event."""
    token = is_following_event.set(True)
    try:
        yield
    finally:
        is_following_event.reset(token)


# Published so filters can match them, never handed to a body: the run row and its
# durable kind are the substrate's, and a subscriber reacts to the subject.
_ROUTING = frozenset({"run", "kind"})


def matches(published: dict, filters: dict) -> bool:
    """Whether ``published`` has each value of ``filters``, whose names are the lookups of
    ``subscribe``."""
    for lookup, expected in filters.items():
        value: object = published
        for part in lookup.split("__"):
            value = value.get(part) if isinstance(value, dict) else None
        if value != expected:
            return False
    return True


def subscribe(name: str, **filters: Any) -> Callable[[Subscriber], Subscriber]:
    """Register an async subscriber for the named signal.

    ``filters`` are equality matches against the published kwargs; ``__``
    descends into dicts (``subject__type="build"``); a ``Gate`` class stands for
    its ``name``. ``workflow=Build`` narrows to that workflow and to the subject
    that workflow declares, handing the body that subject; ``subject=WorkItem``
    on its own narrows to any workflow about one. A non-matching publication
    skips the subscriber, so the body starts at the real work."""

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
            filters["subject__type"] = subject_class.subject_type
        for lookup, expected in filters.items():
            if isinstance(expected, type) and issubclass(expected, Gate):
                filters[lookup] = expected.name

        async def receiver(_sender: Any, **published: Any) -> None:
            if not matches(published, filters):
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
        # The app server tells core which events the subscriber takes.
        receiver.filters = filters  # type: ignore[attr-defined]
        # weak=False: ``receiver`` is a local closure nothing else references, so a
        # weak ref would drop it the moment registration returns.
        signal(name).connect(receiver, weak=False)
        return fn

    return register


async def publish(name: str, /, **kwargs: Any) -> None:
    """Fire the named signal — each subscriber gets ``kwargs``, awaited in turn.

    A subscriber exception propagates to the publisher: a webhook responds 5xx
    and the provider redelivers; the durable publish steps (run lifecycle,
    ``announce`` fan-out) enable DBOS retries. Delivery is therefore
    at-least-once — subscribers must be idempotent. The name is the sender, so one
    receiver of many signals knows which one it got. In the app server, core publishes the
    signal after the step or the route."""
    # The app server imports the workflows, which import this module.
    from druks.app_server.runs.replay import get_app_server_call
    from druks.db import db_session

    if call := get_app_server_call():
        await call.save_action(db_session(), "announce", name, facts=kwargs)
        return
    with following_event():
        await signal(name).send_async(name, **kwargs)
