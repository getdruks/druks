"""The files and the Python subscribers of an app that take an event in the app server."""

import logging
from collections.abc import Callable

from blinker import default_namespace
from sqlalchemy.ext.asyncio import AsyncSession
from uuid_utils.compat import uuid7

from druks import registry
from druks.accounts.context import current_account_id
from druks.apps import App
from druks.durable.engine import step_session
from druks.manifests import steps
from druks.manifests.datastructures import EventSignIn
from druks.webhooks import WebhookEvent
from druks.workflows import Workflow

from . import calls, schemas
from .constants import EVENT_SEEN
from .errors import get_failure_reason
from .exceptions import CallRefusedError
from .models import Receipt

logger = logging.getLogger(__name__)


async def answer_event(request: schemas.EventRequest) -> dict:
    """The actions of an event: what it starts in the files of its owner, and what its Python
    subscribers do. All of it is one transaction with the receipt, so a repeat gets the
    actions that remain."""
    event_call = calls.RouteCall(
        request.id,
        label=f"event {request.topic}",
        app_name=request.app,
        account_id=request.account_id,
        overrides=request.overrides,
        agents=request.copies.agents,
        refuses_starts=False,
        # An event has no caller and no chat.
        caller={"conversation_id": None, "schedule_id": None, "schedule_item": None},
    )
    event_call.delivery = request.delivery.model_dump() if request.delivery else None
    event_call.event = request.model_dump(mode="json", include={"published_at", "cause", "number"})
    calls.current_route_call.set(event_call)
    current_account_id.set(request.account_id)
    try:
        async with step_session() as session:
            if not await Receipt.get_for_request(session, request.id):
                await _give_event_to_owner(session, request, event_call)
                # Of two calls for one event that run together, the second fails here, and
                # core asks again.
                session.add(
                    Receipt.make_for_request(
                        request.id, name="event", result=None, lifetime=EVENT_SEEN
                    )
                )
    except Exception as error:
        logger.exception("The event %s failed.", request.topic)
        raise CallRefusedError(
            422, "event_failed", f"The event {request.topic} failed: {get_failure_reason(error)}"
        ) from error
    return {"actions": await event_call.list_actions()}


async def _give_event_to_owner(
    session: AsyncSession, request: schemas.EventRequest, event_call: calls.RouteCall
) -> None:
    """Give the event to the files of its owner, and then to the Python subscribers of the
    app. Each start that the files list is an action."""
    topic, facts = request.topic, request.facts
    model = registry.event_registry.get(topic)
    if model and issubclass(model, WebhookEvent):
        # JSON has no time, and a subscriber in web gets one.
        facts = model.model_validate(facts).model_dump()
    owner = (
        registry.get_app(request.app) if request.app else registry.get_workflow(request.workflow)
    )
    starts = []
    if topic in steps.list_file_events(owner) and not steps.is_dropped(facts):
        sign_in = EventSignIn(**request.sign_in) if request.sign_in else None
        starts = await steps.take_event(session, topic, facts, owner=owner, sign_in=sign_in)
    if request.app:
        for receiver in list_python_subscribers(owner, topic):
            await receiver(topic, **facts)
    for start in starts:
        # Each try of core has the same id, so it starts one run.
        await event_call.save_action(
            session,
            "start_listed",
            start["workflow"],
            start=start | {"run_id": str(uuid7())},
            trigger=f"The event {topic}",
        )


def list_python_subscribers(app: type[App], topic: str) -> list[Callable]:
    """The Python subscribers of ``app`` for ``topic``."""
    subscribers = []
    for receiver in default_namespace.signal(topic).receivers_for(topic):
        try:
            owner = registry.get_app_by_module(receiver.__module__)
        except LookupError:
            continue
        if owner is app and hasattr(receiver, "filters"):
            subscribers.append(receiver)
    return subscribers


def describe_subscriptions(owner: type[App] | type[Workflow]) -> list[dict]:
    """The events that ``owner``, an app or the workflow of a Workflow file, takes: those of
    its file, and each Python subscriber with its filters."""
    subscriptions = [
        {"topic": topic, "filters": {}, "is_python": False}
        for topic in sorted(steps.list_file_events(owner))
    ]
    # A Workflow file has no Python.
    if issubclass(owner, App):
        subscriptions += [
            {"topic": topic, "filters": calls.to_json_value(receiver.filters), "is_python": True}
            for topic in sorted(default_namespace)
            for receiver in list_python_subscribers(owner, topic)
        ]
    return subscriptions
