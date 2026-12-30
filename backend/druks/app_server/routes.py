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
from .copies import find_names, read_copies
from .exceptions import AppServerDownError, AppServerNotReachedError
from .steps import find_workflow

# A route also gets the headers that it declares. Each other header stays in web, because an
# edge can put a credential in any of them.
_SENT_HEADERS = {"accept", "accept-language", "content-type", "host", "user-agent"}
# The first two name the bytes that the app server sent to core, and web sends its own.
_DROPPED_HEADERS = {"content-length", "transfer-encoding", "set-cookie"}


def make_router(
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


def join_openapi(api: FastAPI, documents: dict[str, dict]) -> None:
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
    is_joined = hasattr(api.state, "app_server_openapi")
    api.state.app_server_openapi = (paths, schemas)
    api.openapi_schema = None
    if is_joined:
        return
    generate = api.openapi

    def join() -> dict:
        document = generate()
        paths, schemas = api.state.app_server_openapi
        for path, operations in paths.items():
            served = document["paths"].setdefault(path, {})
            for method, operation in operations.items():
                # The gates of a route are in web, and its operation there names them.
                served[method] = served.get(method, {}) | operation
        document.setdefault("components", {}).setdefault("schemas", {}).update(schemas)
        return document

    api.openapi = join


def _make_endpoint(app_server: AppServerClient, route: dict, app: type[App] | None):
    # The gate of a key that is limited to some tools knows a tool by its endpoint, so each
    # route has a function of its own.
    async def call_app_server(
        request: Request,
        session: SessionDep,
        account: Account = Depends(current_account),
        conversation: Conversation | None = Depends(current_conversation),
    ) -> Response:
        body, names = await _check_values(
            session, app, route["checked_values"], await request.body()
        )
        copies = await read_copies(session, accounts=[account.id], app=app, **names)
        overrides = await SettingsOverride.get_app_overrides(session, app and app.name)
        # The app server and the actions can take long, and an action must find a new account.
        await session.commit()
        call = describe_request(
            app_server,
            app,
            request,
            account,
            conversation,
            copies=copies,
            overrides=overrides,
            body=body,
            headers=route["headers"],
        )
        answer = await send(app_server.send_request, app, call)
        await check_confirmation(session, conversation, answer)
        return await finish(answer)

    call_app_server.__doc__ = route["description"]
    return call_app_server


def describe_request(
    app_server: AppServerClient,
    app: type[App] | None,
    request: Request,
    account: Account,
    conversation: Conversation | None,
    *,
    copies: dict,
    overrides: dict,
    body: bytes = b"",
    headers: abc.Iterable[str] = (),
) -> dict:
    """The ``RouteRequest`` for the ``request`` of a caller. ``headers`` are those that the
    route declares."""
    sent_headers = _SENT_HEADERS | set(headers) - {
        "authorization",
        "cookie",
        get_settings().identity.header.lower(),
        CONVERSATION_HEADER.lower(),
    }
    return {
        "id": str(uuid7()),
        "release": app_server.release,
        "app": app.name if app else None,
        **describe_http(
            request,
            body,
            [(name, value) for name, value in request.headers.items() if name in sent_headers],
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


def describe_http(request: Request, body: bytes, headers: abc.Iterable[tuple[str, str]]) -> dict:
    """The fields of a ``RouteRequest`` that are the HTTP request itself."""
    return {
        "method": request.method,
        "path": request.scope["raw_path"].decode("ascii"),
        "query": request.scope["query_string"].decode("latin-1"),
        "headers": list(headers),
        "body": base64.b64encode(body).decode(),
    }


async def check_confirmation(
    session: AsyncSession, conversation: Conversation | None, answer: dict
) -> None:
    """Ask the person of the chat about the start that the app server did not do."""
    if kind := answer["unconfirmed_start"]:
        question = find_workflow(kind)._get_start_question()
        await check_start_confirmation(session, conversation, question=question)


async def _check_values(
    session: AsyncSession, app: type[App] | None, checked_values: dict, body: bytes
) -> tuple[bytes, dict[str, list[str]]]:
    """``body`` with the values that only core can check, as core checked them, and what they
    name, as ``find_names`` gives it. The app server refuses a body or a value that has the wrong
    form."""
    if not checked_values:
        return body, {}
    try:
        given = json.loads(body or b"{}")
    except ValueError:
        return body, {}
    # ast-grep-ignore: rule-3 -- a caller can send any JSON.
    if not isinstance(given, dict):
        return body, {}
    values = {}
    declarations = {}
    for name, checked in checked_values.items():
        entry = spec.Input(name=name, type=checked["type"], many=checked["many"])
        value = given.get(name, checked["default"])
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
    return json.dumps(given | values).encode(), find_names(types, values)


async def send(
    call_app_server: abc.Callable[[dict], abc.Awaitable[dict]], app: type[App] | None, request: dict
) -> dict:
    """The answer of ``call_app_server``, a method of the ``AppServerClient`` of ``app``, to
    ``request``."""
    owner = f"The app {app.name}" if app else "The Workflow file"
    try:
        return await call_app_server(request)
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
def refuse_settings_without_app_server(app: str | None) -> abc.Iterator[None]:
    """The error of a route that asks the app server about the settings of ``app`` and gets no
    answer. The error undoes each change of the route."""
    try:
        yield
    except AppServerDownError as error:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            f"The app {app} does not answer now, and no change is saved. Try again in a minute.",
        ) from error
    except FatalError as error:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(error)) from error


async def finish(answer: dict) -> Response:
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
