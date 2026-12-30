"""Run one route, one page, one board, one webhook or one event of an app in the app server."""

import asyncio
import base64
import inspect
import logging
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from functools import cache
from urllib.parse import unquote

from blinker import default_namespace
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response, status
from fastapi.dependencies.models import Dependant
from fastapi.dependencies.utils import get_flat_params
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute, iter_route_contexts
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.types import Message
from uuid_utils.compat import uuid7

from druks import registry
from druks.accounts.context import current_account_id
from druks.accounts.dependencies import current_account
from druks.accounts.models import Account
from druks.api.dependencies import SessionDep, commit_before_response
from druks.api.errors import add_error_handlers
from druks.apps import App
from druks.apps.exceptions import InvalidSettingsError, SettingRefusedError
from druks.durable.engine import step_session
from druks.events.reads import list_related_keys
from druks.exceptions import PermissionDenied
from druks.manifests import pages, steps
from druks.manifests.actions import get_checked_values, get_workflow_routes
from druks.manifests.datastructures import EventSignIn
from druks.services import Connection
from druks.settings import get_settings
from druks.ui import Page, SubjectActivity
from druks.webhooks import Webhook, WebhookEvent
from druks.webhooks.constants import DELIVERY_SEEN_SECONDS
from druks.workflows import Workflow

from . import calls, schemas
from .constants import EVENT_SEEN
from .exceptions import AppRefusedError, CallRefusedError, NotInAppServerError
from .models import Action, Receipt

logger = logging.getLogger(__name__)


async def run_route(request: schemas.RouteRequest) -> dict:
    """The answer of a route or a page, with the actions that it saved. The route is one
    transaction, which commits before this returns."""
    app = registry.get_app(request.app) if request.app else None
    return await _call_api(get_api(app), calls.RouteCall(request))


async def run_webhook(request: schemas.WebhookRequest) -> dict:
    """The answer of a webhook to one question of core. ``is_handled`` says that the handler
    ran and its writes are saved. A repeat of such a call gets the same answer, with the
    actions that remain."""
    call = calls.WebhookCall(request)
    saved = await _get_saved_answer(request)
    if not saved:
        answer = await _call_api(get_webhook_api(), call)
        # Of two calls for one delivery that run together, one saves its answer.
        saved = await _get_saved_answer(request)
        if not saved:
            return answer | {"is_handled": False}
    return saved | {"is_handled": True, "actions": await _list_actions(call)}


async def _get_saved_answer(request: schemas.WebhookRequest) -> dict | None:
    async with step_session() as session:
        if receipt := await session.get(Receipt, (request.id, 0)):
            return receipt.result


async def _list_actions(call: calls.RouteCall) -> list[dict]:
    async with step_session() as session:
        return [action.dump() for action in await Action.list_for_call(session, call.id)]


async def _call_api(api: FastAPI, call: calls.RouteCall) -> dict:
    """The answer of ``api`` to the request of ``call``, with the actions that it saved."""
    request = call.request
    calls.current_route_call.set(call)
    current_account_id.set(request.account_id)
    answer = {}

    is_body_read = False

    async def receive() -> Message:
        nonlocal is_body_read
        if is_body_read:
            # Starlette then waits for the caller to go away, which core does not tell.
            await asyncio.Event().wait()
        is_body_read = True
        return {"type": "http.request", "body": request.body, "more_body": False}

    async def send(message: Message) -> None:
        if message["type"] == "http.response.start":
            answer["status"] = message["status"]
            answer["headers"] = dump_headers(message["headers"])
        elif message.get("more_body"):
            raise CallRefusedError(
                501,
                "streams",
                f"The route {request.method} {request.path} streams its answer, and the "
                "app server cannot. Return the whole answer.",
            )
        else:
            answer["body"] = base64.b64encode(message.get("body", b"")).decode()

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "scheme": "http",
        "method": request.method,
        "path": unquote(request.path),
        "raw_path": request.path.encode(),
        "root_path": "",
        "query_string": request.query.encode(),
        "headers": [
            (name.lower().encode("latin-1"), value.encode("latin-1"))
            for name, value in request.headers
        ],
    }
    try:
        await api(scope, receive, send)
    except Exception:
        # Starlette raises an error again after its handler logged and answered it.
        if "body" not in answer:
            raise
    return answer | {
        "actions": await _list_actions(call),
        "unconfirmed_start": call.unconfirmed_start,
        "marked_subjects": call.marked_subjects,
        "marked_activity": call.marked_activity,
    }


async def mark_page(app: type[App], page: Page, account: Account | None) -> dict:
    """The serialization context of ``page`` in the app server: the marks for what only core has. An
    activity of a subject that ``account`` cannot see has no mark. Core decides that for a
    sign-in, because it has the sign-ins."""
    route_call = calls.current_route_call.get()
    shown = {
        ((block.subject.subject_type, block.subject.subject_id), block.limit)
        for block in page.iter_parts(SubjectActivity)
    }
    related_keys = await list_related_keys(
        app, [subject for subject, _ in shown if subject[0] != Connection.subject_type], account
    )
    return {
        "statuses": route_call.mark_statuses(page.subjects()),
        "activity_marks": {
            (subject, limit): route_call.mark_activity(
                subject, limit, related_keys.get(subject, {})
            )
            for subject, limit in shown
            if subject in related_keys or subject[0] == Connection.subject_type
        },
    }


def dump_headers(headers: Iterable[tuple[bytes, bytes]]) -> list[tuple[str, str]]:
    return [(name.decode("latin-1"), value.decode("latin-1")) for name, value in headers]


@cache
def get_webhook_api() -> FastAPI:
    """One route that answers for each webhook of the apps."""
    api = FastAPI(
        openapi_url=None, dependencies=[Depends(commit_before_response, scope="function")]
    )
    add_error_handlers(api)
    api.add_api_route("/{path:path}", _answer_webhook, methods=["GET", "POST"])
    return api


async def _answer_webhook(request: Request, session: SessionDep) -> Response:
    asked = calls.current_route_call.get().request
    webhook = registry.webhook_registry.get(asked.webhook)(
        request, asked.path_values, get_settings()
    )
    webhook.raw_body = asked.body
    match asked.asks:
        case "address_check":
            return await webhook.respond_to_check()
        case "delivery":
            return JSONResponse(await _describe_delivery(webhook, asked))
    # The check can keep what it found on the webhook, such as the connection of the sender,
    # and each question of core gets a webhook of its own.
    if not (asked.is_managed or await webhook.request_is_authentic()):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "The webhook signature is not correct.")
    if asked.asks == "duplicate":
        return await webhook.on_duplicate()
    try:
        response = await webhook._handle()
    except PermissionDenied as error:
        await session.rollback()
        response = webhook._refuse(error)
    # ast-grep-ignore: rule-3 -- a handler can return any value, and FastAPI makes it JSON.
    if not isinstance(response, Response):
        response = JSONResponse(jsonable_encoder(response))
    if asked.delivery.key:
        saved = {
            "status": response.status_code,
            "headers": dump_headers(response.raw_headers),
            "body": base64.b64encode(response.body).decode(),
        }
        # It commits with the writes of the handler, so a second call repeats none of them.
        expires_at = datetime.now(UTC) + timedelta(seconds=DELIVERY_SEEN_SECONDS)
        session.add(
            Receipt(
                run_id=asked.id, position=0, name="webhook", result=saved, expires_at=expires_at
            )
        )
    return response


async def _describe_delivery(webhook: Webhook, asked: schemas.WebhookRequest) -> dict:
    """What core needs before it claims the delivery."""
    try:
        is_authentic = asked.is_managed or await webhook.request_is_authentic()
    except HTTPException as error:
        return {
            "refusal": {
                "status_code": error.status_code,
                "detail": error.detail,
                "headers": error.headers,
            }
        }
    if is_authentic:
        return {
            "is_authentic": True,
            "key": webhook.get_delivery_key(),
            "actor_id": webhook.get_actor_id(),
        }
    return {"is_authentic": False}


async def list_summaries(request: schemas.SummariesRequest) -> list[dict]:
    """The board that the caller sees, or its one subject that ``request`` names."""
    calls.current_route_call.set(calls.RouteCall(request))
    current_account_id.set(request.account_id)
    app = registry.get_app(request.app)
    [subject_class] = [
        subject for subject in app.subjects() if subject.subject_type == request.subject_type
    ]
    try:
        async with step_session() as session:
            account = await Account.get_current(session)
            if request.subject_id:
                summary = await app._get_summary(subject_class, request.subject_id, account)
                summaries = [summary] if summary else []
            else:
                summaries = await app._list_summaries(subject_class, account)
            return [summary.model_dump(mode="json", by_alias=True) for summary in summaries]
    except Exception as error:
        logger.exception("The board %s of the app %s failed.", request.subject_type, app.name)
        raise CallRefusedError(
            422,
            "board_failed",
            f"The board {request.subject_type} of the app failed: {_get_reason(error)}",
        ) from error


async def answer_settings(request: schemas.SettingsRequest) -> dict:
    """The answer of the code of the app, or why the settings do not take the value."""
    calls.current_route_call.set(calls.SettingsCall(request))
    app = registry.get_app(request.app)
    try:
        # The code of the app can read its rows.
        async with step_session():
            match request.asks:
                case "value":
                    answer = await app.check_setting(
                        request.field, request.value, is_saving=request.is_saving
                    )
                case "problems":
                    answer = await app.list_settings_problems()
                case "choices":
                    answer = await app.list_setting_choices()
        return {"answer": calls.to_json_value(answer)}
    except InvalidSettingsError as error:
        return {"refused_fields": error.problems}
    except SettingRefusedError as error:
        return {"refusal": str(error)}
    except Exception as error:
        logger.exception("The settings of the app %s failed.", app.name)
        raise CallRefusedError(
            422,
            "settings_failed",
            f"The settings of the app {app.name} failed: {_get_reason(error)}",
        ) from error


def _get_reason(error: Exception) -> str:
    # ast-grep-ignore: rule-3 -- the message of another error can hold a credential.
    if isinstance(error, NotInAppServerError):
        return str(error)
    return f"its own code raised {type(error).__name__}"


async def run_event(request: schemas.EventRequest) -> dict:
    """The actions of an event: what it starts in the files of its owner, and what its Python
    subscribers do. All of it is one transaction with the receipt, so a repeat gets the
    actions that remain."""
    call = calls.EventCall(request)
    calls.current_route_call.set(call)
    current_account_id.set(request.account_id)
    try:
        async with step_session() as session:
            if not await session.get(Receipt, (request.id, 0)):
                await _take_event(session, call)
                # Of two calls for one event that run together, the second fails here, and
                # core asks again.
                session.add(
                    Receipt(
                        run_id=request.id,
                        position=0,
                        name="event",
                        result=None,
                        expires_at=datetime.now(UTC) + EVENT_SEEN,
                    )
                )
    except Exception as error:
        logger.exception("The event %s failed.", request.topic)
        raise CallRefusedError(
            422, "event_failed", f"The event {request.topic} failed: {_get_reason(error)}"
        ) from error
    return {"actions": await _list_actions(call)}


async def _take_event(session: AsyncSession, call: calls.EventCall) -> None:
    """Give the event to the files of its owner, and then to the Python subscribers of the
    app. Each start that the files list is an action."""
    request = call.request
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
        for receiver in list_subscribers(owner, topic):
            await receiver(topic, **facts)
    for start in starts:
        # Each try of core has the same id, so it starts one run.
        await call.save_action(
            session,
            "start_listed",
            start["workflow"],
            start=start | {"run_id": str(uuid7())},
            trigger=f"The event {topic}",
        )


def list_subscribers(app: type[App], topic: str) -> list[Callable]:
    """The Python subscribers of ``app`` for ``topic``."""
    found = []
    for receiver in default_namespace.signal(topic).receivers_for(topic):
        try:
            owner = registry.get_app_by_module(receiver.__module__)
        except LookupError:
            continue
        if owner is app and hasattr(receiver, "filters"):
            found.append(receiver)
    return found


def describe_subscriptions(owner: type[App] | type[Workflow]) -> list[dict]:
    """The events that ``owner``, an app or the workflow of a Workflow file, takes: those of
    its file, and each Python subscriber with its filters."""
    taken = [
        {"topic": topic, "filters": {}, "is_python": False}
        for topic in sorted(steps.list_file_events(owner))
    ]
    # A Workflow file has no Python.
    if issubclass(owner, App):
        taken += [
            {"topic": topic, "filters": calls.to_json_value(receiver.filters), "is_python": True}
            for topic in sorted(default_namespace)
            for receiver in list_subscribers(owner, topic)
        ]
    return taken


async def count_pages(request: schemas.CountsRequest) -> dict[str, int]:
    """The number beside each page of an App file, by the address of the page."""
    async with step_session() as session:
        account = await session.get_one(Account, request.account_id)
        return await pages.count_waiting_rows(
            registry.get_app(request.app), request.waiting, account
        )


async def read_rows(request: schemas.RowsRequest) -> list[dict]:
    """What an item of the Inbox shows of each row of ``request``, in the same order: its
    title and the links to its parents when the account sees it. A row of a Python app has the
    title that its run holds, no parents, and does not read as deleted, as in web."""
    current_account_id.set(request.account_id)
    app = registry.get_app(request.app)
    async with step_session() as session:
        account = await session.get_one(Account, request.account_id)
        deleted = set()
        visible = {}
        if app.has_app_file:
            deleted = await pages.list_deleted_identities(app, request.rows)
            rows = await pages.get_rows_by_identity(app, request.rows, account)
            for identity, row in rows.items():
                parents = await pages.list_parent_links(app, row)
                visible[identity] = {
                    "title": row.key,
                    "parents": [link.model_dump(mode="json", by_alias=True) for link in parents],
                }
        else:
            for identity in await list_related_keys(app, request.rows, account):
                visible[identity] = {"title": None, "parents": []}
        return [
            {
                "is_deleted": identity in deleted,
                "is_visible": identity in visible,
                **visible.get(identity, {}),
            }
            for identity in request.rows
        ]


@cache
def get_api(app: type[App] | None) -> FastAPI:
    """The routes of ``app`` at their paths in web, with its pages. With None, those that
    start the Workflow files."""
    api = FastAPI(
        openapi_url=None, dependencies=[Depends(commit_before_response, scope="function")]
    )
    add_error_handlers(api)
    api.dependency_overrides[current_account] = get_caller
    if not app:
        api.include_router(get_workflow_routes())
        return api
    for router in [app._get_page_routes(), *list_own_routers(app)]:
        api.include_router(router, prefix=f"/api/{app.name}", tags=[app.name])
    return api


def list_own_routers(app: type[App]) -> list[APIRouter]:
    """The routers of ``app`` without its uploads, which core keeps, and without its pages and
    boards, which read the runs."""
    segments = ["pages", "uploads", *(subject.subject_type for subject in app.subjects())]
    left_out = {f"{app.name}:{segment}" for segment in segments}
    return [
        router for router in app.get_routers(app.discover()) if left_out.isdisjoint(router.tags)
    ]


async def get_caller(session: SessionDep) -> Account | None:
    """The ``current_account`` of a route. Core let the caller through."""
    return await Account.get_current(session)


def list_header_names(dependant: Dependant) -> list[str]:
    """The headers that a route declares. Web sends no other header of the caller."""
    names = []
    # A header can be a field of a Pydantic model, which this makes flat.
    for parameter in get_flat_params(Dependant(header_params=dependant.header_params)):
        name = parameter.alias
        if name == parameter.name and getattr(parameter.field_info, "convert_underscores", True):
            name = name.replace("_", "-")
        names.append(name.lower())
    for dependency in dependant.dependencies:
        names += list_header_names(dependency)
    return names


def describe_openapi(app: type[App] | None) -> dict:
    """The routes of ``app`` in the OpenAPI document of web, from which web makes the tools."""
    document = get_api(app).openapi()
    return {
        "paths": document["paths"],
        "schemas": document.get("components", {}).get("schemas", {}),
    }


def describe_webhooks(app: type[App]) -> list[dict]:
    """The webhooks in the package of ``app``. Those of a service of Druks stay in web."""
    return [
        {"name": name, "provider": webhook.provider, "path": webhook.path}
        for name, webhook in registry.webhook_registry._items.items()
        if name.startswith(f"{app.package}.")
    ]


def describe_routes(app: type[App] | None) -> list[dict]:
    """What web needs to put a route of its own before each route of ``app``."""
    checked = get_checked_values(app)
    routes = []
    for route in iter_route_contexts(get_api(app).routes):
        # Web has one route for all pages.
        if app and f"{app.name}:pages" in route.tags:
            continue
        # ast-grep-ignore: rule-3 -- an author can put any route on a router.
        if not isinstance(route.original_route, APIRoute):
            raise AppRefusedError(
                f"The app {app.name} has the route {route.path}, which is no HTTP route of "
                "FastAPI, and the app server runs no other. Remove it."
            )
        routes.append(
            {
                "path": route.path,
                "methods": sorted(route.methods),
                "operation_id": route.operation_id,
                "tags": list(route.tags),
                "description": inspect.getdoc(route.endpoint) or "",
                "checked_values": checked.get(route.operation_id, {}),
                "headers": list_header_names(route.dependant),
            }
        )
    return routes
