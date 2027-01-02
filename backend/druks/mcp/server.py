import asyncio
import inspect
import json
import re
from collections import defaultdict
from collections.abc import Callable, Generator
from contextlib import suppress
from contextvars import Context, ContextVar
from functools import partial
from typing import Any
from urllib.parse import urlsplit

import httpx2
from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi
from fastapi.routing import APIRoute, RouteContext, iter_route_contexts
from fastmcp import FastMCP
from fastmcp.exceptions import FastMCPError, NotFoundError, ToolError
from fastmcp.server.auth import AccessToken, MultiAuth, TokenVerifier
from fastmcp.server.dependencies import get_access_token, get_http_request
from fastmcp.server.http import StarletteWithLifespan
from fastmcp.server.middleware import AuthMiddleware, CallNext, Middleware, MiddlewareContext
from fastmcp.server.providers import Provider
from fastmcp.server.providers.openapi import MCPType, OpenAPIProvider, OpenAPITool, RouteMap
from fastmcp.tools import ToolResult
from fastmcp.utilities.authorization import AuthCheck, AuthContext
from fastmcp.utilities.openapi import HTTPRoute
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.types import CallToolRequestParams, ToolAnnotations
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer
from starlette.routing import Route

from druks.accounts.context import (
    current_schedule_id,
    current_schedule_item,
    current_start_confirmed,
)
from druks.accounts.exceptions import InvalidPatError
from druks.accounts.models import Account, PersonalAccessToken
from druks.api.exceptions import (
    AgentApiError,
    InvalidToolArguments,
    RunNotFound,
    ToolNotAvailable,
    get_refusal,
)
from druks.apps.exceptions import AppBotError
from druks.catalog import Catalog
from druks.chat.channels.mcp.constants import MCP_KEY_NAME
from druks.chat.channels.mcp.services import Mcp
from druks.chat.constants import CONVERSATION_HEADER
from druks.chat.enums import ConversationSource
from druks.chat.models import Conversation
from druks.database import session_scope
from druks.durable.enums import RunState
from druks.durable.models import Run
from druks.manifests.spec import make_label
from druks.mcp.auth import SignInProxy, get_identity
from druks.mcp.constants import ARGUMENT_TEXT_LIMIT, BEARER_PREFIX, RUN_FAILED_MESSAGE
from druks.mcp.enums import AllowedTools, Toolkit
from druks.mcp.exceptions import (
    IdentityLookupError,
    InvalidAgentToolError,
    ToolCallRefused,
)
from druks.mcp.inbound import check_arguments, get_druks_account_token
from druks.models import snake_name
from druks.registry import get_definitions, is_sealed, iter_apps, iter_bots
from druks.settings import get_settings

# The key and the chat that a tool runs with, in place of those of the caller.
_call_headers: ContextVar[dict[str, str] | None] = ContextVar("mcp_call_headers", default=None)
# The catalog of the release that was current when the request came.
_catalog: ContextVar[Catalog] = ContextVar("mcp_catalog")
# The tool that runs now and its arguments, for a route that keeps them until the person
# confirms the start.
current_tool_call: ContextVar[tuple[str, dict] | None] = ContextVar(
    "current_tool_call", default=None
)

_INSTRUCTIONS = """\
Druks coordinates durable agent runs over shared work items. Start with
list_open_subjects. Each workflow's run and latestAgentCall ids feed the
id-keyed tools.
get_gate returns a parked run's ask, a bounded artifact chunk, and parkedAt.
answer_gate takes the gate only when ask.presentation is in_app. A person
answers an external ask at ask.url. Report where instead of answering.
answer_gate must echo that parkedAt unchanged. It names the exact question that
the answer is for. A repeat answer reports already_answered. get_agent_call
returns bounded transcript and stderr tails, never full payloads. cancel_run
records its reason as the run's failure. retry_run reruns a failed run from
where it stopped. continue_run does so on the current version of its manifest
file. list_run_secrets returns the secrets that the sandboxes of a
run got from Druks, never a value. It also returns the reason when a sandbox
got none.
get_usage is the caller's quota and today's spend.
There is no push channel. Poll list_open_subjects at ~30s intervals while
waiting. A tool failure is one JSON object, {code, message, retryable}.
"""


class PatTokenVerifier(TokenVerifier):
    async def verify_token(self, token: str) -> AccessToken | None:
        # Auth middleware runs before the request dependency binds a session. The
        # authenticate call stamps last_used_at.
        try:
            async with session_scope() as session:
                pat = await PersonalAccessToken.authenticate(session, token)
                return AccessToken(
                    token=token,
                    client_id=pat.token_prefix,
                    scopes=[],
                    claims={
                        "account_id": pat.account_id,
                        "pat_id": pat.id,
                        "allowed_tools": pat.allowed_tools,
                    },
                )
        except InvalidPatError:
            return


class CallerPat(httpx2.Auth):
    # OpenAPI header forwarding removes Authorization. Druks restores the route's bearer here.
    def auth_flow(
        self, request: httpx2.Request
    ) -> Generator[httpx2.Request, httpx2.Response, None]:
        if headers := _call_headers.get():
            # All people on an app's MCP connection share its bot account, so the account check
            # cannot keep them apart. The caller's identity and conversation never pass.
            for name in (get_settings().identity.header, CONVERSATION_HEADER):
                request.headers.pop(name, None)
            request.headers.update(headers)
        else:
            try:
                incoming = get_http_request()
            except RuntimeError:
                incoming = None
            bearer = incoming.headers.get("authorization") if incoming else None
            if bearer:
                request.headers["Authorization"] = bearer
        yield request


class RequestCatalog(Middleware):
    """Reads the catalog once for a list of tools or a call. FastMCP asks tool by tool who
    sees it, and each answer would read the catalog again."""

    async def on_call_tool(
        self, context: MiddlewareContext[Any], call_next: CallNext[Any, Any]
    ) -> Any:
        async with session_scope() as session:
            catalog = await Catalog.current(session)
        context_token = _catalog.set(catalog)
        try:
            return await call_next(context)
        finally:
            _catalog.reset(context_token)

    on_list_tools = on_call_tool


class PersonToolCall(Middleware):
    async def on_call_tool(
        self,
        context: MiddlewareContext[CallToolRequestParams],
        call_next: CallNext[CallToolRequestParams, ToolResult],
    ) -> ToolResult:
        token = get_access_token()
        if not token.claims.get("person") or context.message.name == "get_run":
            return await call_next(context)

        tool = await context.fastmcp_context.fastmcp.get_tool(context.message.name)
        try:
            person = await get_identity(token.token)
            if person.id != token.claims["person"]["id"]:
                raise IdentityLookupError("The identity endpoint named another person.")
        except IdentityLookupError as error:
            address = urlsplit(get_settings().manager.authorization_endpoint)
            origin = f"{address.scheme}://{address.netloc}"
            raise ToolNotAvailable(
                f"The sign-in service refused the call. See {origin} for the reason."
            ) from error

        catalog = _catalog.get()
        app_name = catalog.tools[tool.name].app
        async with session_scope() as session:
            connection = await Mcp.get_for_app(session, app_name)
            if not connection:
                raise ToolNotAvailable("MCP is off for this app. Ask the app's operator.")
            conversation = await Conversation.get_or_create_for_user(
                session,
                connection,
                account_id=connection.account_id,
                source=ConversationSource.MCP,
                user_id=person.id,
                user_name=person.name,
                user_phone="",
                thread_id="",
            )
            bot = catalog.get_bot(app_name)
            tools = tuple(get_tool_name(name, [app_name], {app_name}) for name in bot.user_tools)
            key = await get_druks_account_token(
                session, account_id=connection.account_id, allowed_tools=tools, name=MCP_KEY_NAME
            )
            headers = {"Authorization": key.secrets["value"], CONVERSATION_HEADER: conversation.id}

        context_token = _call_headers.set(headers)
        try:
            return await call_next(context)
        finally:
            _call_headers.reset(context_token)


class ToolErrors(Middleware):
    # Every tool failure reaches the agent as the agent routes' JSON body,
    # {code, message, retryable}. fastmcp writes a route's refusal into the error
    # text as a Python dict. It keeps the response on the error's cause.
    async def on_call_tool(
        self,
        context: MiddlewareContext[CallToolRequestParams],
        call_next: CallNext[CallToolRequestParams, ToolResult],
    ) -> ToolResult:
        try:
            return await call_next(context)
        except AgentApiError as error:
            body = {"code": error.code, "message": str(error), "retryable": error.retryable}
        except ToolError as error:
            body = get_refusal(error.__cause__.response)
        raise ToolError(json.dumps(body))


class StrictInputValidation(Middleware):
    # A derived tool drops an argument that its route does not declare, and a null that
    # the schema of its argument does not accept. The route then sees the argument as
    # absent. fastmcp's strict_input_validation covers only function tools.
    async def on_call_tool(
        self,
        context: MiddlewareContext[CallToolRequestParams],
        call_next: CallNext[CallToolRequestParams, ToolResult],
    ) -> ToolResult:
        tool = await context.fastmcp_context.fastmcp.get_tool(context.message.name)
        arguments = context.message.arguments or {}
        check_arguments(tool.name, tool.parameters, arguments)
        token = current_tool_call.set((tool.name, arguments))
        try:
            return await call_next(context)
        except ToolError as error:
            # A route refusal keeps its response. fastmcp wraps the refusal of a Druks
            # tool, so Druks raises it again as it is. Without either, fastmcp refused to
            # build the request from these arguments. Its wrapper holds the reason.
            if isinstance(error.__cause__, httpx2.HTTPStatusError):
                raise
            if isinstance(error.__cause__, AgentApiError):
                raise error.__cause__ from None
            raise InvalidToolArguments(tool.name, reason=str(error.__cause__.__cause__)) from error
        finally:
            current_tool_call.reset(token)


async def run_tool(
    session: AsyncSession,
    account_id: str,
    tool: str,
    arguments: dict,
    *,
    scoped_to: str,
    allowed_tools: AllowedTools,
    key_name: str,
    conversation_id: str | None = None,
    schedule_id: str | None = None,
    schedule_item: dict | None = None,
) -> object:
    """Run a tool as the agent of a chat or of a schedule, for a person who confirmed the
    start or the schedule, and return its answer. Raises ``ToolCallRefused`` when the tool
    refuses. Commits ``session``.

    The tool runs in this process, and its key passes the same checks as in a request from
    outside. The confirmation and the schedule are context variables, so no such request
    can set them."""
    # The API builds this server after it mounts all apps.
    from druks.api.server import app  # noqa: PLC0415

    # The agent chose the tool and its arguments, so the tool acts only where the agent
    # acts: in the chats of its box.
    key = await get_druks_account_token(
        session, account_id, allowed_tools, name=key_name, scoped_to=scoped_to
    )
    # The route reads the key and locks the conversation in its own transaction.
    await session.commit()
    authorization = key.secrets["value"]
    token = await PatTokenVerifier().verify_token(authorization.removeprefix(BEARER_PREFIX))
    headers = {"Authorization": authorization}
    if conversation_id:
        headers[CONVERSATION_HEADER] = conversation_id
    # The tool runs in a context of its own, as for a request from outside.
    context = Context()
    context.run(auth_context_var.set, AuthenticatedUser(token))
    context.run(_call_headers.set, headers)
    context.run(current_start_confirmed.set, True)
    context.run(current_schedule_id.set, schedule_id)
    context.run(current_schedule_item.set, schedule_item)
    try:
        result = await asyncio.create_task(
            app.state.mcp_server.call_tool(tool, arguments), context=context
        )
    except (FastMCPError, NotFoundError) as error:
        reason = str(error)
        # A refusal of the MCP layer itself is plain text.
        with suppress(ValueError):
            reason = json.loads(reason)["message"]
        raise ToolCallRefused(reason) from error
    # fastmcp wraps an answer that is not an object.
    content = result.structured_content or {}
    return content["result"] if content.keys() == {"result"} else content


async def get_chat_command(
    name: str, account: Account, allowed_tools: AllowedTools
) -> tuple[str, dict] | None:
    """The tool that ``name`` starts with ``!``, and its input schema. None when the
    account or its agent cannot use it."""
    # The API builds this server after it mounts all apps.
    from druks.api.server import app  # noqa: PLC0415

    catalog = await Catalog.current(account.session)
    tool = next((tool for tool in catalog.tools.values() if tool.command == name), None)
    if not tool or (allowed_tools is not Toolkit.ALL and tool.name not in allowed_tools):
        return
    if tool.app and not await account.can_use_app(catalog.apps[tool.app]):
        return
    if await is_available(get_tools(app).preconditions[tool.name]):
        return tool.name, tool.parameters


def list_argument_rows(arguments: dict) -> list[str]:
    """The arguments of a tool as a list for a person, in Markdown."""
    return [
        f"- {make_label(snake_name(name))}: {get_argument_text(value)}"
        for name, value in arguments.items()
    ]


def get_argument_text(value: object) -> str:
    """A value that an agent gave, on one line. It adds no formatting and no link to the
    text around it."""
    text = " ".join(str(value).split())
    if len(text) > ARGUMENT_TEXT_LIMIT:
        text = f"{text[:ARGUMENT_TEXT_LIMIT]}…"
    return re.sub(r"([\\`*\[\]<>])", r"\\\1", text)


async def is_available(preconditions: list[Callable]) -> bool:
    try:
        for check in preconditions:
            await check()
    except ToolNotAvailable:
        return False
    return True


_TOOL_TAGS = frozenset({"agent", "bot", "browser", "rig"})


def _validate_agent_tools(api: FastAPI) -> None:
    # The provider logs component-fn errors instead of raising them. A derived tool
    # then cannot refuse boot, which is why this checks the routes before the
    # derivation. api.routes holds routers that FastAPI has not included yet. The
    # contexts iterator is the one view with the merged tags of every route. The
    # check owns only the two demands of the author: an explicit operation_id and a
    # docstring. The framework derives the app prefix, which the author never
    # repeats (see _namespace_app_operations).
    mounted_tags: set[str] = set()
    bot_operations: defaultdict[str, set[str]] = defaultdict(set)
    for route in iter_route_contexts(api.routes):
        if not isinstance(route.original_route, APIRoute):
            continue
        mounted_tags.update(route.tags)
        if not _TOOL_TAGS & set(route.tags):
            continue

        where = f"{'/'.join(sorted(route.methods or ()))} {route.path}"
        if not route.operation_id:
            raise InvalidAgentToolError(where, "an explicit operation_id is required")
        if not inspect.getdoc(route.endpoint):
            raise InvalidAgentToolError(where, "a non-empty endpoint docstring is required")
        if "bot" in route.tags:
            for tag in route.tags:
                bot_operations[tag].add(route.operation_id)
    # The loader tags every route of an app with its name. The app of a Bot has its
    # routes mounted exactly when its name is among the tags.
    for bot in iter_bots():
        unknown_tools = sorted({*bot.user_tools, *bot.admin_tools} - bot_operations[bot.app])
        if bot.app in mounted_tags and unknown_tools:
            raise AppBotError(
                f"Bot {bot.id} names {', '.join(unknown_tools)}. No route of app {bot.app!r} "
                "tagged bot declares that operation_id. Tag the route with bot, or remove "
                "the name."
            )


def _get_app_name(tags: list[str], app_names: set[str]) -> str:
    return next((tag for tag in tags if tag in app_names), "")


def get_tool_name(operation_id: str, tags: list[str], app_names: set[str]) -> str:
    # The id of an app's operation is f"{app}_{operation_id}". The author never
    # repeats the prefix. The loader tags every app route with the name of its app.
    # Among the tags of an operation, the one that names an installed app is the
    # owner. A platform operation carries no such tag and keeps its declared id.
    # Boot refuses an app id that already carries the prefix. A prefixed id here is
    # one that this function derived before. It passes through unchanged.
    app = _get_app_name(tags, app_names)
    if app and not operation_id.startswith(f"{app}_"):
        return f"{app}_{operation_id}"
    return operation_id


def _namespace_app_operations(spec: dict, app_names: set[str]) -> None:
    # Rename each app operation to its namespaced id. The provider reads the tool
    # name of an agent operation from the spec. This refuses a derived id that
    # collides with the explicit id of another route. Two derived ids can still be
    # one: _install_app_namespacing refuses that for tools. Without the derivation,
    # the clash shows in the author's code. The framework owns the naming and must
    # show the clash itself.
    existing_ids = {
        operation["operationId"]
        for operations in spec["paths"].values()
        for operation in operations.values()
    }
    for path, operations in spec["paths"].items():
        for operation in operations.values():
            operation_id = operation["operationId"]
            derived = get_tool_name(operation_id, operation.get("tags", []), app_names)
            if derived != operation_id:
                if derived in existing_ids:
                    raise InvalidAgentToolError(
                        path,
                        f"derived operation id {derived!r} collides with existing "
                        "operation id of another route. Change the app name or the "
                        "operation_id of one of the two. In an App file or a Workflow file, "
                        "the operation_id comes from the name of the workflow or the record",
                    )
                operation["operationId"] = derived


def list_tool_routes(api: FastAPI) -> dict[str, tuple[RouteContext, str]]:
    """The route of each tool and the app that owns it, by the name of the tool. The app is
    empty for a tool of Druks. Refuses two routes of one name."""
    # The identity gate holds a tools-limited token to these routes. It finds them
    # by the endpoint that a request matched. A key that names one tool would pass
    # the gate of every route with that name, so boot refuses two of them.
    app_names = api.state.app_names
    routes = {}
    for route in iter_route_contexts(api.routes):
        if not isinstance(route.original_route, APIRoute) or not _TOOL_TAGS & set(route.tags):
            continue
        name = get_tool_name(route.operation_id, list(route.tags), app_names)
        if name in routes:
            raise InvalidAgentToolError(
                _get_route_address(route),
                f"its tool name {name!r} is also the tool name of "
                f"{_get_route_address(routes[name][0])}. "
                "Change the app name or the operation_id of one of the two. In an App file "
                "or a Workflow file, the operation_id comes from the name of the workflow "
                "or the record",
            )
        routes[name] = route, _get_app_name(list(route.tags), app_names)
    return routes


def _get_route_address(route: RouteContext) -> str:
    return f"{'/'.join(sorted(route.methods or ()))} {route.path}"


def _install_app_namespacing(api: FastAPI) -> None:
    # The namespace goes on the document that api.openapi() builds, not on the cached
    # route contexts of FastAPI, which a later build discards. FastAPI builds the document
    # again when the starts of the Workflow files changed, and each fresh build derives the
    # ids again. generate() returns the cached schema when it is warm. namespaced() then has
    # no guard of its own. The derivation is idempotent. A warm cache keeps the prefixed ids
    # as they are.
    generate = api.openapi

    def namespaced() -> dict:
        spec = generate()
        _namespace_app_operations(spec, api.state.app_names)
        return spec

    api.openapi = namespaced


def _list_chat_commands(api: FastAPI, app_names: set[str]) -> dict[str, str]:
    """The tool of each name that a person types after ``!`` in a chat: the workflows of the
    files, and the agent tools of the Python apps."""
    # Manifest actions import Workflow, which loads Chat and this server.
    from druks.manifests.actions import get_start_operation, list_workflow_files  # noqa: PLC0415

    commands = {file.name: get_start_operation(file) for _, file in list_workflow_files()}
    python_apps = set()
    for app in iter_apps():
        if app.has_app_file:
            for workflow in app.manifest.workflows:
                if workflow.runs.on_demand:
                    commands[f"{app.name}.{workflow.name}"] = get_tool_name(
                        get_start_operation(workflow), [app.name], app_names
                    )
        elif not app.builtin:
            python_apps.add(app.name)
    for route in iter_route_contexts(api.routes):
        if isinstance(route.original_route, APIRoute) and "agent" in route.tags:
            app_name = _get_app_name(list(route.tags), app_names)
            if app_name in python_apps:
                commands[f"{app_name}.{route.operation_id}"] = get_tool_name(
                    route.operation_id, [app_name], app_names
                )
    return commands


def _list_tool_preconditions(
    routes: list[RouteContext], app_names: set[str]
) -> dict[str, list[Callable]]:
    # A coroutine dependency that takes no parameters can only check configuration
    # and raise. It is a precondition, not a request resource. The list of tools
    # shows the tool that it guards only while it holds.
    return {
        get_tool_name(route.operation_id, list(route.tags), app_names): [
            depends.dependency
            for depends in route.dependencies
            if inspect.iscoroutinefunction(depends.dependency)
            and not inspect.signature(depends.dependency).parameters
        ]
        for route in routes
        if _TOOL_TAGS & set(route.tags)
    }


def _visible_while(preconditions: list[Callable], app_name: str) -> AuthCheck:
    async def is_visible(context: AuthContext) -> bool:
        # The MCP layer binds no request session.
        async with session_scope() as session:
            if not await is_available(preconditions):
                return False
            if context.token.claims.get("person"):
                return bool(await Mcp.get_for_app(session, app_name))
            if app_name:
                account = await Account.get(session, id=context.token.claims["account_id"])
                return await account.can_use_app(_catalog.get().apps[app_name])
        return True

    return is_visible


def _prepare_tool(
    tools: dict[str, OpenAPITool],
    tool_preconditions: dict[str, list[Callable]],
    app_names: set[str],
    route: HTTPRoute,
    tool: OpenAPITool,
) -> None:
    tools[tool.name] = tool
    is_read = route.method == "GET"
    tool.annotations = ToolAnnotations(
        read_only_hint=is_read,
        destructive_hint=not is_read and route.extensions.get("x-destructive", True),
        idempotent_hint=route.extensions.get("x-idempotent", False),
    )
    # Claude Code defers every MCP tool until the agent searches for it. An agent that
    # never searches denies the tool. This key loads the tool upfront. Other clients
    # ignore it.
    tool.meta = {"anthropic/alwaysLoad": True}
    # Only an account that can use the app sees a tool of the app.
    app_name = _get_app_name(route.tags, app_names)
    preconditions = tool_preconditions[route.operation_id]
    if preconditions or app_name:
        tool.auth = _visible_while(preconditions, app_name)


def _derive_tools(api: FastAPI, routes: list[RouteContext]) -> dict[str, OpenAPITool]:
    """The tool of each of ``routes`` that an agent, a Bot or the box of a browser calls, by
    name."""
    app_names = api.state.app_names
    document = get_openapi(title=api.title, version=api.version, routes=routes)
    _namespace_app_operations(document, app_names)
    tools = {}
    preconditions = _list_tool_preconditions(routes, app_names)
    OpenAPIProvider(
        openapi_spec=document,
        client=api.state.mcp_client,
        route_maps=[
            *(RouteMap(tags={tag}, mcp_type=MCPType.TOOL) for tag in sorted(_TOOL_TAGS)),
            RouteMap(mcp_type=MCPType.EXCLUDE),
        ],
        mcp_component_fn=partial(_prepare_tool, tools, preconditions, app_names),
    )
    return tools


class Tools:
    """What Druks knows of the tools of one release: those of the routes that it mounted at
    its start, and the start of each Workflow file of the release."""

    def __init__(self, api: FastAPI, *, earlier: "Tools | None" = None) -> None:
        # Manifest actions import Workflow, which loads Chat and this server.
        from druks.manifests.actions import (  # noqa: PLC0415
            get_start_operation,
            list_workflow_files,
        )

        app_names = api.state.app_names
        self.definitions = get_definitions()
        operations = {get_start_operation(file) for _, file in list_workflow_files()}
        routes = [
            route
            for route in iter_route_contexts(api.routes)
            if isinstance(route.original_route, APIRoute)
        ]
        starts = [route for route in routes if route.operation_id in operations]
        self.of_mounted = earlier and earlier.of_mounted
        if not self.of_mounted:
            mounted = [route for route in routes if route not in starts]
            self.of_mounted = _derive_tools(api, mounted)
        # Releases with the same file have the same route of it, and so the same endpoint.
        made = earlier.of_starts if earlier else {}
        self.of_starts = {
            route.endpoint: made.get(route.endpoint) or _derive_tools(api, [route])
            for route in starts
        }
        self.by_name = {**self.of_mounted}
        for tools in self.of_starts.values():
            self.by_name |= tools
        # The tool of each endpoint, for a key that is limited to some tools.
        self.names = {route.endpoint: name for name, (route, _) in list_tool_routes(api).items()}
        # The tool of each name that a person types after ``!`` in a chat.
        self.commands = _list_chat_commands(api, app_names)
        self.preconditions = _list_tool_preconditions(routes, app_names)


def get_tools(api: FastAPI) -> Tools:
    """The tools of the release that the caller works on."""
    if api.state.tools.definitions is not get_definitions():
        api.state.tools = Tools(api, earlier=api.state.tools)
    return api.state.tools


def set_agent_tools(api: FastAPI, app_names: set[str]) -> None:
    """Keep in ``web`` the tool of each of its own routes, for ``get_tool_names``. ``app_names``
    are the apps that have routes here."""
    api.state.app_names = app_names
    api.state.agent_tools = {
        route.endpoint: name for name, (route, _) in list_tool_routes(api).items()
    }


def get_tool_names(api: FastAPI) -> dict[Callable, str]:
    """The tool of each endpoint, for the gate of a token that is limited to some tools.
    ``web`` forwards each route that a release brings."""
    return api.state.agent_tools if is_sealed() else get_tools(api).names


class ReleaseTools(Provider):
    """The tools of the current release. FastMCP asks for them at each list and at each call,
    so a start of Druks makes the server once for every release."""

    def __init__(self, api: FastAPI) -> None:
        super().__init__()
        self._api = api

    async def _list_tools(self) -> list[OpenAPITool]:
        return [*get_tools(self._api).by_name.values()]


async def _is_visible(context: AuthContext) -> bool:
    if context.component.name == "get_run":
        if context.token.claims.get("person"):
            async with session_scope() as session:
                for app_name in _catalog.get().apps:
                    if await Mcp.get_for_app(session, app_name):
                        return True
        return False
    if context.token.claims.get("person"):
        if "bot" not in context.component.tags:
            return False
        catalog = _catalog.get()
        app_name = catalog.tools[context.component.name].app
        bot = catalog.get_bot(app_name)
        return bool(
            bot
            and context.component.name
            in {get_tool_name(name, [app_name], {app_name}) for name in bot.user_tools}
        )

    # A limited key lists and calls only the tools it names. Any other key gets the
    # Druks toolkit: the agent tools, never a tool only a Bot or a browser call calls.
    allowed = context.token.claims["allowed_tools"]
    if allowed is not None:
        return context.component.name in allowed
    return "agent" in context.component.tags


async def get_run(run_id: str) -> dict:
    """Read the state of a run that you started with another tool of this server.

    run_id is the run id that the tool gave when it started the run. The answer has
    state, result, and failure. The state is one of these:

    - scheduled: the run waits to start.
    - running: the run does its work.
    - parked: the run waits for an answer from someone else. You cannot give that answer.
    - finished: the run ended. result is what the run reports.
    - failed: the run stopped with an error. failure says so, with no error details.
    - cancelled: someone stopped the run. failure gives the reason, if they gave one.
    - orphaned: Druks lost the run. It will never run.

    While the state is scheduled, running, or parked, wait about 30 seconds. Then call
    again. Stop at finished, failed, cancelled, or orphaned. Do not call again after that.
    A run that you did not start gives the same error as a run that does not exist.
    This tool still answers when the sign-in service refuses the other tools.
    """
    # Chat's service imports the MCP tool names.
    from druks.chat.service import get_result_message  # noqa: PLC0415

    person = get_access_token().claims["person"]
    async with session_scope() as session:
        run = await session.scalar(
            select(Run)
            .join(Conversation, Conversation.id == Run.conversation_id)
            .where(
                Run.id == run_id,
                Conversation.source == ConversationSource.MCP,
                Conversation.user_id == person["id"],
            )
            .options(undefer(Run.result))
        )
        if not run:
            raise RunNotFound(run_id)
        state = RunState(run.state)
        result = None
        failure = None

        if state == RunState.FINISHED:
            result = await get_result_message(run, result=run.result)
        elif state == RunState.FAILED:
            failure = RUN_FAILED_MESSAGE
        elif state == RunState.CANCELLED:
            failure = run.failure
        return {"state": state, "result": result, "failure": failure}


def create_mcp_app(api: FastAPI) -> StarletteWithLifespan:
    _validate_agent_tools(api)
    api.state.app_names = {app.name for app in iter_apps()}
    _install_app_namespacing(api)
    # Druks builds the client here and not through from_fastapi, which owns the transport.
    # raise_app_exceptions=False makes an app crash reach the tool as the app's
    # sanitized 500. The tool needs no mask. The error codes reach the agent.
    api.state.mcp_client = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=api, raise_app_exceptions=False),
        base_url="http://druks",
        auth=CallerPat(),
    )
    api.state.tools = Tools(api)
    proxy = SignInProxy() if get_settings().manager.authorization_endpoint.strip() else None
    if proxy:
        auth = MultiAuth(server=proxy, verifiers={"pat": PatTokenVerifier()})
    else:
        auth = PatTokenVerifier()
    server = FastMCP(
        name="druks",
        website_url="https://docs.druks.ai/connect-your-agent",
        providers=[ReleaseTools(api)],
        instructions=_INSTRUCTIONS,
        auth=auth,
        lifespan=proxy.lifespan if proxy else None,
        middleware=[
            RequestCatalog(),
            AuthMiddleware(auth=_is_visible),
            ToolErrors(),
            PersonToolCall(),
            StrictInputValidation(),
        ],
    )
    api.state.mcp_server = server
    server.tool(
        get_run,
        annotations=ToolAnnotations(
            read_only_hint=True, destructive_hint=False, idempotent_hint=True
        ),
        meta={"anthropic/alwaysLoad": True},
    )
    mcp_app = server.http_app(path="/mcp", stateless_http=True, json_response=False)
    if proxy:
        routes = []
        for route in mcp_app.routes:
            if route.path == "/mcp":
                routes.append(route)
            elif not route.path.startswith("/.well-known/"):
                routes.append(Route(f"/mcp{route.path}", route.endpoint, methods=route.methods))
        mcp_app.routes[:] = routes + [
            route
            for route in auth.get_well_known_routes("/mcp")
            if route.path
            in (
                "/.well-known/oauth-protected-resource/mcp",
                "/.well-known/oauth-authorization-server/mcp",
            )
        ]
    return mcp_app
