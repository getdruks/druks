"""The routes and the pages of an app in the app server: their API, one request to it, and
what the manifest says about them."""

import asyncio
import base64
import inspect
from collections.abc import Iterable
from functools import cache
from urllib.parse import unquote

from fastapi import Depends, FastAPI
from fastapi.dependencies.models import Dependant
from fastapi.dependencies.utils import get_flat_params
from fastapi.routing import APIRoute, iter_route_contexts
from starlette.types import Message

from druks import registry
from druks.accounts.context import current_account_id
from druks.accounts.dependencies import current_account
from druks.accounts.models import Account
from druks.api.dependencies import SessionDep, commit_before_response
from druks.api.errors import add_error_handlers
from druks.apps import App
from druks.manifests.actions import get_checked_values, get_workflow_routes

from . import calls, schemas
from .exceptions import AppRefusedError, CallRefusedError


async def answer_route(request: schemas.RouteRequest) -> dict:
    """The answer of a route or a page, with the actions that it saved. The route is one
    transaction, which commits before this returns."""
    app = registry.get_app(request.app) if request.app else None
    return await send_to_api(get_route_api(app), request, calls.RouteCall.from_request(request))


async def send_to_api(
    api: FastAPI, request: schemas.RouteRequest, route_call: calls.RouteCall
) -> dict:
    """The answer of ``api`` to ``request``, with the actions that ``route_call`` saved."""
    calls.current_route_call.set(route_call)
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
        "actions": await route_call.list_actions(),
        "unconfirmed_start": route_call.unconfirmed_start,
        "marked_subjects": route_call.marked_subjects,
        "marked_activity": route_call.marked_activity,
    }


def dump_headers(headers: Iterable[tuple[bytes, bytes]]) -> list[tuple[str, str]]:
    return [(name.decode("latin-1"), value.decode("latin-1")) for name, value in headers]


@cache
def get_route_api(app: type[App] | None) -> FastAPI:
    """The routes of ``app`` at their paths in web, with its pages. With None, those that
    start the Workflow files."""
    api = FastAPI(
        openapi_url=None, dependencies=[Depends(commit_before_response, scope="function")]
    )
    add_error_handlers(api)
    api.dependency_overrides[current_account] = get_current_account
    if not app:
        api.include_router(get_workflow_routes())
        return api
    # Core keeps the uploads, and has the runs that a board reads. The pages come first.
    segments = ["pages", "uploads", *(subject.subject_type for subject in app.subjects())]
    left_out = {f"{app.name}:{segment}" for segment in segments}
    other_routers = [
        router for router in app.get_routers(app.discover()) if left_out.isdisjoint(router.tags)
    ]
    for router in [app._get_page_routes(), *other_routers]:
        api.include_router(router, prefix=f"/api/{app.name}", tags=[app.name])
    return api


async def get_current_account(session: SessionDep) -> Account | None:
    """The ``current_account`` of a route. Core let the caller through."""
    return await Account.get_current(session)


def describe_routes(app: type[App] | None) -> list[dict]:
    """What web needs to put a route of its own before each route of ``app``."""
    checked_values = get_checked_values(app)
    routes = []
    for route in iter_route_contexts(get_route_api(app).routes):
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
                "checked_values": checked_values.get(route.operation_id, {}),
                "headers": list_header_names(route.dependant),
            }
        )
    return routes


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
    document = get_route_api(app).openapi()
    return {
        "paths": document["paths"],
        "schemas": document.get("components", {}).get("schemas", {}),
    }
