"""The events of web that the app server takes. Core saves one job for each app and each Workflow
file that takes an event, and the job gives it the event after the commit of the publisher."""

import asyncio
import logging
from collections import defaultdict
from contextvars import Context
from dataclasses import asdict
from datetime import UTC, datetime
from functools import partial

from blinker import default_namespace, signal
from dbos import DBOS, EnqueueOptions, StepOptions
from dbos import error as dbos_error
from sqlalchemy.ext.asyncio import AsyncSession
from uuid_utils.compat import uuid7

from druks import registry, workflows
from druks.accounts import context
from druks.durable.constants import TASK_QUEUE
from druks.durable.engine import bound_session, enqueue_in_transaction, step_session
from druks.durable.enums import WorkflowEvent
from druks.durable.exceptions import FatalError
from druks.manifests import steps as file_steps
from druks.manifests.constants import MAX_HOPS
from druks.signals import matches
from druks.user_settings.models import SettingsOverride

from .actions import do_actions, event_number, notify_failure
from .calls import to_json_value
from .constants import EVENT_FAILED_REASON, EVENT_WORKFLOW, GIVE_UP_AFTER
from .copies import read_copies

logger = logging.getLogger(__name__)

_MAX_WAIT_SECONDS = 10 * 60


def connect_events(manifest: dict) -> None:
    """Listen to each event that an app or a Workflow file of ``manifest`` takes."""
    filters_by_topic = defaultdict(lambda: defaultdict(list))
    for app in manifest["apps"]:
        if app["status"] != "loaded":
            continue
        for taken in app["subscriptions"]:
            filters_by_topic[taken["topic"]][app["name"], None].append(taken["filters"])
    for workflow in manifest["workflows"]:
        for taken in workflow["subscriptions"]:
            filters_by_topic[taken["topic"]][None, workflow["kind"]].append(taken["filters"])
    for topic, filters_by_owner in filters_by_topic.items():
        # The receiver has no other reference.
        signal(topic).connect(_make_receiver(filters_by_owner), weak=False)


def disconnect_events() -> None:
    """Stop listening to each event for the app server. ``connect_events`` connects the receivers of
    a new manifest."""
    for topic, event in default_namespace.items():
        for receiver in list(event.receivers_for(topic)):
            if receiver.__module__ == __name__:
                event.disconnect(receiver)


def _make_receiver(filters_by_owner: dict[tuple[str | None, str | None], list[dict]]):
    async def receive(topic: str, /, **published) -> None:
        try:
            facts = to_json_value(published)
        except ValueError as error:
            names = [app or workflow for app, workflow in filters_by_owner]
            logger.error("%s cannot take the event %s: %s", ", ".join(names), topic, error)
            return
        taking = [
            owner
            for owner, all_filters in filters_by_owner.items()
            if any(matches(facts, filters) for filters in all_filters)
        ]
        if taking:
            await _save_jobs(topic, facts, taking)

    return receive


async def _save_jobs(topic: str, facts: dict, owners: list[tuple[str | None, str | None]]) -> None:
    """Save a job for each of ``owners`` in the transaction of the publish."""
    # The depth of a run limits a chain with runs in it.
    number = 1 if workflows.current_workflow.get(None) else event_number.get() + 1
    if number > MAX_HOPS:
        logger.error(
            "The event %s goes to nobody: it ends a chain of %s events with no run between them.",
            topic,
            number,
        )
        return
    delivery = context.current_delivery.get()

    async def describe_event(session: AsyncSession) -> dict:
        cause = await workflows.get_cause(session)
        return {
            "topic": topic,
            "facts": facts,
            "account_id": context.current_account_id.get(),
            "delivery": delivery._asdict() if delivery else None,
            "published_at": datetime.now(UTC).isoformat(),
            "cause": cause._asdict() if cause else None,
            "number": number,
        }

    async def enqueue_jobs(session: AsyncSession, event: dict, publish_id: str) -> None:
        for app, workflow in owners:
            options: EnqueueOptions = {
                "workflow_name": EVENT_WORKFLOW,
                "queue_name": TASK_QUEUE,
                "workflow_id": f"{publish_id}:{app or workflow}",
            }
            await enqueue_in_transaction(session, options, app, workflow, event)

    async def enqueue_in_step(session: AsyncSession) -> None:
        # Another try of the checkpoint has the same id, so it makes no second job.
        publish_id = f"{DBOS.workflow_id}:{DBOS.step_id}"
        await enqueue_jobs(session, await describe_event(session), publish_id)

    is_in_body = DBOS.workflow_id and not DBOS.step_status
    if is_in_body and topic != WorkflowEvent.SCHEDULED:
        await file_steps.run_recorded(f"{topic}.send", enqueue_in_step)
        return
    async with bound_session() as session:
        event = await describe_event(session)
        saving = enqueue_jobs(session, event, str(uuid7()))
        if is_in_body:
            # A replay of a start does not publish it again, so it must find no checkpoint
            # here. DBOS refuses an enqueue in a body, and with no context it sees none.
            await asyncio.create_task(saving, context=Context())
        else:
            await saving


@DBOS.workflow(name=EVENT_WORKFLOW)
async def run_event_job(app_name: str | None, workflow_kind: str | None, event: dict) -> None:
    """Give ``event`` to the app ``app_name`` or to the Workflow file ``workflow_kind`` of the app
    server, and do what the app server answers. Core tries for a day."""
    topic = event["topic"]
    owner = app_name or workflow_kind
    published_at = datetime.fromisoformat(event["published_at"])

    def has_time_left(error: Exception) -> bool:
        logger.warning("%s did not take the event %s: %s", owner, topic, error)
        return datetime.now(UTC) - published_at < GIVE_UP_AFTER

    retries: StepOptions = {
        "retries_allowed": True,
        "max_interval_seconds": _MAX_WAIT_SECONDS,
        # ``has_time_left`` ends the tries.
        "max_attempts": 10_000,
        "should_retry": has_time_left,
    }
    try:
        answer = await DBOS.run_step_async(
            StepOptions(name="send", **retries),
            partial(_send_to_owner, app_name, workflow_kind, event | {"id": DBOS.workflow_id}),
        )
    except dbos_error.DBOSException:
        # Such as a cancel. No other try can repair the job itself.
        raise
    except Exception as error:  # noqa: BLE001 -- the app server can fail for any reason
        logger.error(
            "Druks gave up after a day: %s did not take the event %s: %s", owner, topic, error
        )
        await notify_failure(
            event["account_id"],
            reason=EVENT_FAILED_REASON,
            body=f"Druks tried for a day and could not give the event {topic} to {owner}: {error}",
        )
        return
    await do_actions(answer["actions"])


async def _send_to_owner(app_name: str | None, workflow_kind: str | None, event: dict) -> dict:
    """The answer of the release that the app server serves now."""
    if app_name:
        owner = registry.app_registry.get(app_name)
    else:
        owner = registry.workflow_registry.get(workflow_kind)
    if not owner:
        raise FatalError(f"Druks has no app and no Workflow file {app_name or workflow_kind}.")
    sign_in = None
    async with step_session() as session:
        if sign_in_id := event["facts"].get("sign_in"):
            sign_in = await file_steps.read_sign_in(sign_in_id, [owner] if app_name else [])
        copies = await read_copies(
            session,
            account_ids=[event["account_id"]],
            sign_in_ids=[sign_in.id] if sign_in else [],
            app=owner if app_name else None,
        )
        overrides = await SettingsOverride.get_app_overrides(session, app_name)
    return await owner.app_server.send_event_request(
        event
        | {
            "app": app_name,
            "workflow": workflow_kind,
            "sign_in": asdict(sign_in) if sign_in else None,
            "copies": copies,
            "overrides": overrides,
        }
    )
