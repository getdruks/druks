"""The routes of an app of an app server in web. Each one lets the caller through as in web, and
the app server runs it."""

import base64
import json
from collections import abc
from contextlib import contextmanager

import pydantic
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession
from uuid_utils.compat import uuid7

from druks.accounts.context import current_schedule_id, current_schedule_item
from druks.accounts.dependencies import current_account
from druks.accounts.models import Account
from druks.api.dependencies import SessionDep
from druks.apps import App
from druks.chat.constants import CONVERSATION_HEADER
from druks.chat.dependencies import current_conversation
from druks.chat.models import Conversation
from druks.chat.service import check_start_confirmation, refuses_starts
from druks.durable.exceptions import FatalError
from druks.manifests import actions as file_actions
from druks.manifests import python_types, spec
from druks.settings import get_settings
from druks.user_settings.models import SettingsOverride

from .actions import describe_action, do_actions
from .client import AppServerClient
from .copies import find_rows_to_copy, read_copies
from .exceptions import AppServerDownError, AppServerNotReachedError
from .starts import find_workflow

# A route also gets the headers that it declares. Each other header stays in web, because an
# edge can put a credential in any of them.
_SENT_HEADERS = {"accept", "accept-language", "content-type", "host", "user-agent"}
# The first two name the bytes that the app server sent to core, and web sends its own.
_DROPPED_HEADERS = {"content-length", "transfer-encoding", "set-cookie"}


def make_api_router(
    app_server: AppServerClient, routes: list[dict], app: type[App] | None
) -> APIRouter:
    """A route for each of ``routes``, which the manifest of ``app_server`` gives for ``app``."""
    # The paths of the manifest are those of web, and ``mount`` adds the prefix of the app.
    prefix = f"/api/{app.name}" if app else ""
    router = APIRouter()
    for route in routes:
        router.add_api_route(
            route["path"].removeprefix(prefix),
            _make_endpoint(app_server, route, app),
            methods=route["methods"],
            operation_id=route["operation_id"],
            tags=[tag for tag in route["tags"] if not app or tag != app.name],
        )
    return router


def add_openapi_documents(api: FastAPI, documents: dict[str, dict]) -> None:
    """Put each of ``documents``, which the manifest gives for the routes of an app, in the
    OpenAPI document of ``api``. The routes of web take any body, and the tools for agents get
    their arguments from the document. A second call replaces the documents of the first."""
    paths = {}
    schemas = {}
    for owner, document in documents.items():
        # Two apps can have a schema of the same name.
        prefix = "#/components/schemas/"
        renamed = json.dumps(document).replace(f'"{prefix}', f'"{prefix}{owner}__')
        document = json.loads(renamed)
        schemas |= {f"{owner}__{name}": schema for name, schema in document["schemas"].items()}
        paths |= document["paths"]
    is_added = hasattr(api.state, "app_server_openapi")
    api.state.app_server_openapi = (paths, schemas)
    api.openapi_schema = None
    if is_added:
        return
    generate_web_document = api.openapi

    def generate_document() -> dict:
        document = generate_web_document()
        paths, schemas = api.state.app_server_openapi
        for path, operations in paths.items():
            served = document["paths"].setdefault(path, {})
            for method, operation in operations.items():
                # The gates of a route are in web, and its operation there names them.
                served[method] = served.get(method, {}) | operation
        document.setdefault("components", {}).setdefault("schemas", {}).update(schemas)
        return document

    api.openapi = generate_document


def _make_endpoint(app_server: AppServerClient, route: dict, app: type[App] | None):
    # The gate of a key that is limited to some tools knows a tool by its endpoint, so each
    # route has a function of its own.
    async def call_app_server(
        http_request: Request,
        session: SessionDep,
        account: Account = Depends(current_account),
        conversation: Conversation | None = Depends(current_conversation),
    ) -> Response:
        body, names = await _check_body_values(
            session, app, route["checked_values"], await http_request.body()
        )
        copies = await read_copies(session, account_ids=[account.id], app=app, **names)
        overrides = await SettingsOverride.get_app_overrides(session, app and app.name)
        # The app server and the actions can take long, and an action must find a new account.
        await session.commit()
        request = make_route_request(
            app,
            http_request,
            account,
            conversation,
            copies=copies,
            overrides=overrides,
            body=body,
            declared_headers=route["headers"],
        )
        answer = await send_or_refuse(app_server.send_route_request, app, request)
        await ask_to_confirm_start(session, conversation, answer)
        return await do_actions_and_respond(answer)

    call_app_server.__doc__ = route["description"]
    return call_app_server


def make_route_request(
    app: type[App] | None,
    http_request: Request,
    account: Account,
    conversation: Conversation | None,
    *,
    copies: dict,
    overrides: dict,
    body: bytes = b"",
    declared_headers: abc.Iterable[str] = (),
) -> dict:
    """The ``RouteRequest`` for the ``http_request`` of a caller. ``declared_headers`` are those
    that the route declares."""
    sent_headers = _SENT_HEADERS | set(declared_headers) - {
        "authorization",
        "cookie",
        get_settings().identity.header.lower(),
        CONVERSATION_HEADER.lower(),
    }
    return {
        "id": str(uuid7()),
        "app": app.name if app else None,
        **describe_http_request(
            http_request,
            body,
            [(name, value) for name, value in http_request.headers.items() if name in sent_headers],
        ),
        "account_id": account.id,
        "copies": copies,
        "overrides": overrides,
        "refuses_starts": refuses_starts(conversation),
        "caller": {
            "conversation_id": conversation.id if conversation else None,
            "schedule_id": current_schedule_id.get(),
            "schedule_item": current_schedule_item.get(),
        },
    }


def describe_http_request(
    http_request: Request, body: bytes, headers: abc.Iterable[tuple[str, str]]
) -> dict:
    """The fields of a ``RouteRequest`` that are the HTTP request itself."""
    return {
        "method": http_request.method,
        "path": http_request.scope["raw_path"].decode("ascii"),
        "query": http_request.scope["query_string"].decode("latin-1"),
        "headers": list(headers),
        "body": base64.b64encode(body).decode(),
    }


async def ask_to_confirm_start(
    session: AsyncSession, conversation: Conversation | None, answer: dict
) -> None:
    """Ask the person of the chat about the start that the app server did not do."""
    if kind := answer["unconfirmed_start"]:
        question = find_workflow(kind)._get_start_question()
        await check_start_confirmation(session, conversation, question=question)


async def _check_body_values(
    session: AsyncSession, app: type[App] | None, checked_values: dict, body: bytes
) -> tuple[bytes, dict[str, list[str]]]:
    """``body`` with the values that only core can check, as core checked them, and what they
    name, as ``find_rows_to_copy`` gives it. The app server refuses a body or a
    value that has the wrong form."""
    if not checked_values:
        return body, {}
    try:
        sent_values = json.loads(body or b"{}")
    except ValueError:
        return body, {}
    # ast-grep-ignore: rule-3 -- a caller can send any JSON.
    if not isinstance(sent_values, dict):
        return body, {}
    values = {}
    declarations = {}
    for name, checked in checked_values.items():
        entry = spec.Input(name=name, type=checked["type"], many=checked["many"])
        value = sent_values.get(name, checked["default"])
        try:
            values[name] = pydantic.TypeAdapter(python_types.value_type(entry, {})).validate_python(
                value
            )
        except pydantic.ValidationError:
            continue
        declarations[name] = entry
    types = {name: entry.type for name, entry in declarations.items()}
    await file_actions.check_users_and_files(session, app, types, values)
    values = await file_actions.check_repositories(values, declarations)
    values = await file_actions.check_sign_ins(session, values, declarations)
    return json.dumps(sent_values | values).encode(), find_rows_to_copy(types, values)


async def send_or_refuse(
    send_request: abc.Callable[[dict], abc.Awaitable[dict]], app: type[App] | None, request: dict
) -> dict:
    """The answer of ``send_request``, a method of the ``AppServerClient`` of ``app``, to
    ``request``, or the error of the route."""
    owner = f"The app {app.name}" if app else "The Workflow file"
    try:
        return await send_request(request)
    except AppServerNotReachedError as error:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            f"{owner} does not run now, and nothing changed. Try again in a minute.",
        ) from error
    except AppServerDownError as error:
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            f"{owner} gave no answer. The change can be saved already. Look at it before you "
            "try again.",
        ) from error
    except FatalError as error:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(error)) from error


@contextmanager
def refuse_without_app_server(message: str) -> abc.Iterator[None]:
    """The error of a route that reads from the app server. ``message`` is for a person, when the
    app server does not answer."""
    try:
        yield
    except AppServerDownError as error:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, message) from error
    except FatalError as error:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(error)) from error


@contextmanager
def refuse_settings_without_app_server(app_name: str | None) -> abc.Iterator[None]:
    """The error of a route that asks the app server about the settings of ``app_name`` and gets no
    answer. The error undoes each change of the route."""
    with refuse_without_app_server(
        f"The app {app_name} does not answer now, and no change is saved. Try again in a minute."
    ):
        yield


async def do_actions_and_respond(answer: dict) -> Response:
    """Do the actions of the route, and give its answer to the caller."""
    body = base64.b64decode(answer["body"])
    results = await do_actions(answer["actions"])
    for action, result in zip(answer["actions"], results, strict=True):
        if refusal := result.get("refusal"):
            is_denied = refusal["class"] == "PermissionDenied"
            raise HTTPException(
                status.HTTP_403_FORBIDDEN if is_denied else status.HTTP_409_CONFLICT,
                f"The change is saved, and Druks did not {describe_action(action)}: "
                f"{refusal['message']}",
            )
        if run_id := result.get("run_id"):
            # The start can join a run that lives or that waits.
            body = body.replace(action["fields"]["run_id"].encode(), run_id.encode())
    response = Response(body, answer["status"])
    for name, value in answer["headers"]:
        if name not in _DROPPED_HEADERS:
            response.headers.append(name, value)
    return response
