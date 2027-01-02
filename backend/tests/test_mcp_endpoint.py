import json
import re
import shutil
import sys
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Literal
from unittest.mock import AsyncMock

import httpx
import httpx2
import pytest
from conftest import (
    confirmed_start,
    connect_provider,
    connect_service,
    finish_agent_run,
    make_test_note,
    seed_note_agent_run,
    seed_note_run,
    set_endpoint,
)
from druks.accounts.context import (
    current_account_id,
    current_conversation_id,
    current_key_scope,
    current_schedule_id,
)
from druks.accounts.enums import AccountKind
from druks.accounts.models import Account, PersonalAccessToken
from druks.agents.constants import PRIVATE_AGENT_MESSAGE
from druks.agents.models import Agent
from druks.api.exceptions import AgentApiError, InvalidToolArguments
from druks.api.server import _agent_api_error_handler, _row_refused_handler, mcp_app
from druks.apps import App, loader
from druks.browser.constants import BROWSER_TOOLS
from druks.catalog import writer
from druks.chat import service as chat
from druks.chat.channels.slack.channel import SlackChannel
from druks.chat.channels.whatsapp.constants import WAHA_AUDIENCE
from druks.chat.constants import CHAT_KEY_NAME, CONVERSATION_HEADER, REFUSED_MESSAGE
from druks.chat.dependencies import current_conversation
from druks.chat.enums import ConversationSource, MessageRole, MessageState
from druks.chat.exceptions import StartConfirmationRequired
from druks.chat.models import Conversation, Message, Reminder
from druks.chat.workflows import RunTask
from druks.contrib.software_factory.app import SoftwareFactory
from druks.contrib.software_factory.enums import Status
from druks.contrib.software_factory.models import Project, ProjectRepo, Ticket
from druks.contrib.software_factory.ticketing.base import Tracker
from druks.contrib.software_factory.workflows import Build
from druks.durable.engine import enqueue_in_transaction
from druks.durable.models import Artifact, Run
from druks.harnesses.providers import OpenAiProvider
from druks.manifests.exceptions import RowRefusedError
from druks.manifests.pointer import pointer
from druks.manifests.release_files import ReleaseFiles
from druks.manifests.tables import change_file_tables
from druks.mcp import server
from druks.mcp.enums import Toolkit
from druks.mcp.exceptions import InvalidAgentToolError
from druks.mcp.inbound import check_arguments
from druks.mcp.server import create_mcp_app, get_tools
from druks.notifications.models import Notification
from druks.redis import get_client
from druks.registry import get_workflow
from druks.schedules.constants import SCHEDULE_KEY_NAME
from druks.schedules.exceptions import ScheduleSkipped
from druks.schedules.models import Schedule
from druks.schedules.service import call_tool, report_skip
from druks.secrets.enums import SecretKind
from druks.secrets.models import VaultSecret
from druks.services.exceptions import UnknownTicketError
from druks.services.github import Github
from druks.teams.models import Team
from druks.testing import asgi_client, configure_app_for_test, make_settings, seed_run
from druks.usage.models import UsageScrape
from druks.workflows import _UNATTENDED_INPUT_KEY, Workflow, current_workflow
from druks_field_notes.models import Note
from druks_field_notes.workflows import Summarize
from fastapi import APIRouter, Depends, FastAPI, Request
from fastmcp.client import Client
from fastmcp.client.transports import StreamableHttpTransport
from sqlalchemy import func, insert, select
from starlette.routing import Route

_START_WORKFLOW = Workflow.start.__func__

_IN_APP_ASK = {
    "presentation": "in_app",
    "controls": [
        {"id": "approve", "label": "Approve", "note_required": False},
        {"id": "request_changes", "label": "Request changes", "note_required": True},
    ],
    "questions": [],
}

_INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "probe", "version": "0"},
    },
}
_WIRE_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}

# tools/list order is route declaration order: the subjects router mounts
# between the runs and gateway routers.
_BROWSER_TOOL_NAMES = [
    "browser_navigate",
    "browser_sign_in",
    "browser_evaluate",
    "browser_snapshot",
    "browser_text",
    "browser_action",
]
_TOOL_NAMES = [
    "cancel_run",
    "retry_run",
    "continue_run",
    "list_run_secrets",
    "list_schedules",
    "create_schedule",
    "change_schedule",
    "stop_schedule",
    "list_open_subjects",
    "get_gate",
    "answer_gate",
    "get_agent_call",
    "get_usage",
]
_BOARD_TOOLS = {
    "software_factory_create_ticket",
    "software_factory_get_ticket",
    "software_factory_update_ticket",
    "software_factory_set_status",
    "software_factory_add_comment",
}


@pytest.fixture
def app(tmp_path, druks_db):
    return configure_app_for_test(settings=make_settings(tmp_path), authenticated=False)


@asynccontextmanager
async def live(app):
    # pytest-asyncio runs fixture setup and the test body in separate tasks. A fixture
    # would strand the endpoint's anyio task group, so each test enters it.
    async with app.router.lifespan_context(app):
        yield app


@pytest.fixture
async def account(druks_db):
    return await Account.get_or_create(druks_db, "op@example.com")


@pytest.fixture
async def pat_token(druks_db, account):
    _, token = await PersonalAccessToken.create(druks_db, account_id=account.id, name="agent")
    return token


@pytest.fixture
def resume_spy(monkeypatch):
    calls = []

    async def _spy(self, **fields):
        calls.append({"id": self.id, **fields})
        return True

    monkeypatch.setattr(Run, "resume", _spy)
    return calls


def _get_http_client(app, **kwargs) -> httpx2.AsyncClient:
    """An HTTP client that sends to ``app`` in-process, as an MCP transport opens it."""
    kwargs.pop("verify", None)  # meaningless for the in-process transport
    return httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="http://druks.test", **kwargs
    )


def _client(
    app, token: str, *, mode: Literal["auto", "legacy"] = "auto", headers: dict | None = None
) -> Client:
    transport = StreamableHttpTransport(
        "http://druks.test/mcp",
        headers=headers,
        auth=token,
        httpx_client_factory=partial(_get_http_client, app),
    )
    return Client(transport, mode=mode)


async def _call_error(client: Client, name: str, arguments: dict) -> dict:
    result = await client.call_tool(name, arguments, raise_on_error=False)
    assert result.is_error
    return json.loads(result.content[0].text)


def _wire_size(structured: dict) -> int:
    return len(json.dumps(structured, separators=(",", ":"), default=str).encode())


async def test_mcp_rejects_missing_and_dead_tokens(druks_db, app, account):
    row, token = await PersonalAccessToken.create(druks_db, account_id=account.id, name="agent")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://druks.test"
    ) as wire:
        anonymous = await wire.post("/mcp", json=_INIT, headers=_WIRE_HEADERS)
        assert anonymous.status_code == 401
        assert anonymous.headers["www-authenticate"].startswith("Bearer")

        garbage = await wire.post(
            "/mcp",
            json=_INIT,
            headers={**_WIRE_HEADERS, "Authorization": "Bearer druks_pat_bogus_bogus"},
        )
        assert garbage.status_code == 401
        assert 'error="invalid_token"' in garbage.headers["www-authenticate"]

        bearer = {**_WIRE_HEADERS, "Authorization": f"Bearer {token}"}
        row.expires_at = datetime.now(UTC) - timedelta(days=1)
        await druks_db.flush()
        expired = await wire.post("/mcp", json=_INIT, headers=bearer)
        assert expired.status_code == 401

        row.expires_at = datetime.now(UTC) + timedelta(days=1)
        await row.revoke()
        revoked = await wire.post("/mcp", json=_INIT, headers=bearer)
        assert revoked.status_code == 401


async def test_mcp_subpaths_never_reach_the_spa(app):
    # An unowned /mcp/* subpath must answer JSON 404, never the SPA's HTML.
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://druks.test"
    ) as wire:
        for method in ("GET", "POST"):
            stray = await wire.request(method, "/mcp/child")
            assert stray.status_code == 404
            assert stray.headers["content-type"].startswith("application/json")


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_tools_list_pins_platform_and_app_tools(app, pat_token, mode):
    async with live(app), _client(app, pat_token, mode=mode) as client:
        if mode == "auto":
            assert client.protocol_version == "2026-07-28"
        tools = {tool.name: tool for tool in await client.list_tools()}

    assert list(tools)[:6] == _BROWSER_TOOL_NAMES
    assert list(tools)[6:19] == _TOOL_NAMES
    assert list(tools)[19:] == [
        "chat_list_conversations",
        "chat_read_thread",
        "chat_read_file",
        "chat_require_tag",
        "chat_ask",
        "chat_show",
        "chat_connect",
        "chat_run_task",
        "chat_start_conversation",
        "chat_list_reminders",
        "chat_create_reminder",
        "chat_cancel_reminder",
        "software_factory_start",
        "software_factory_review",
    ]

    expected_annotations = {
        "cancel_run": (False, True, True),
        "retry_run": (False, False, False),
        "list_run_secrets": (True, False, False),
        "list_open_subjects": (True, False, False),
        "get_gate": (True, False, False),
        "answer_gate": (False, False, True),
        "get_agent_call": (True, False, False),
        "get_usage": (True, False, False),
    }
    for name, expected in expected_annotations.items():
        annotations = tools[name].annotations
        assert (
            annotations.read_only_hint,
            annotations.destructive_hint,
            annotations.idempotent_hint,
        ) == expected
        assert tools[name].description
        assert tools[name].meta["anthropic/alwaysLoad"] is True

    for name in ("software_factory_review", "software_factory_start"):
        app_tool = tools[name]
        assert (
            app_tool.annotations.read_only_hint,
            app_tool.annotations.destructive_hint,
            app_tool.annotations.idempotent_hint,
        ) == (False, True, False)
        assert app_tool.description

    # Derived schemas keep the routes' own shapes and constraints.
    assert tools["answer_gate"].input_schema["required"] == ["run", "parkedAt", "control"]
    reason = tools["cancel_run"].input_schema["properties"]["reason"]
    assert (reason["minLength"], reason["maxLength"]) == (1, 500)
    ask = tools["chat_ask"]
    choices = ask.input_schema["properties"]["choices"]
    assert choices["maxItems"] == 4
    assert (choices["items"]["type"], choices["items"]["required"]) == ("object", ["label"])
    assert choices["items"]["properties"]["description"]["maxLength"] == 100
    assert ask.input_schema["required"] == ["question"]
    assert ask.input_schema["properties"]["fields"]["type"] == "string"
    # The blocks are one text, so no schema of the blocks reaches the model provider.
    show = tools["chat_show"]
    assert show.input_schema["required"] == ["blocks"]
    assert show.input_schema["properties"]["blocks"]["type"] == "string"
    assert "$defs" not in show.input_schema
    services = tools["chat_connect"].input_schema["properties"]["services"]
    assert (services["minItems"], services["items"]["required"]) == (
        1,
        ["slug", "is_required", "purpose"],
    )
    assert not tools["list_open_subjects"].input_schema.get("required")
    assert not tools["get_usage"].input_schema.get("required")


async def test_issues_ticket_tools_read_and_comment_as_the_pat_account(app, account, pat_token):
    await SoftwareFactory.override_setting("tracker", "druks")
    project = await Project.create(name="Acme")
    repo = await ProjectRepo.create(project_id=project.id, full_name="acme/widget")
    ticket = await Ticket.create(
        project_repo=repo, title="Add an endpoint", description="do the thing"
    )

    async with live(app), _client(app, pat_token) as client:
        names = {tool.name for tool in await client.list_tools()}
        fetched = (
            await client.call_tool("software_factory_get_ticket", {"identifier": ticket.identifier})
        ).structured_content
        commented = (
            await client.call_tool(
                "software_factory_add_comment",
                {"identifier": ticket.identifier, "body": "first plan"},
            )
        ).structured_content
        reread = (
            await client.call_tool("software_factory_get_ticket", {"identifier": ticket.identifier})
        ).structured_content

    assert "software_factory_get_ticket" in names
    assert "software_factory_add_comment" in names
    assert fetched["description"] == "do the thing"
    assert fetched["comments"] == []
    assert commented["author"] == account.username
    assert commented["body"] == "first plan"
    assert [line["body"] for line in reread["comments"]] == ["first plan"]
    assert reread["comments"][0]["author"] == account.username


async def test_an_agent_unassigns_a_ticket_with_a_null_assignee(app, account, pat_token):
    await SoftwareFactory.override_setting("tracker", "druks")
    project = await Project.create(name="Acme")
    repo = await ProjectRepo.create(project_id=project.id, full_name="acme/widget")
    ticket = await Ticket.create(project_repo=repo, title="Add an endpoint", assignee_id=account.id)

    async with live(app), _client(app, pat_token) as client:
        retitled = (
            await client.call_tool(
                "software_factory_update_ticket",
                {"identifier": ticket.identifier, "title": "Add a route"},
            )
        ).structured_content
        await client.call_tool(
            "software_factory_update_ticket",
            {"identifier": ticket.identifier, "assignee_id": None},
        )
        reread = (
            await client.call_tool("software_factory_get_ticket", {"identifier": ticket.identifier})
        ).structured_content

    assert (retitled["assigneeId"], reread["assigneeId"]) == (account.id, None)


async def test_a_ticket_token_reaches_only_its_tools(druks_db, app, account):
    await SoftwareFactory.override_setting("tracker", "druks")
    project = await Project.create(name="Acme")
    repo = await ProjectRepo.create(project_id=project.id, full_name="acme/widget")
    ticket = await Ticket.create(project_repo=repo, title="Add an endpoint")
    _, token = await PersonalAccessToken.create(
        druks_db,
        account_id=account.id,
        name="issues sandbox",
        allowed_tools=["software_factory_get_ticket"],
    )

    async with live(app), _client(app, token) as client:
        names = {tool.name for tool in await client.list_tools()}
        fetched = await client.call_tool(
            "software_factory_get_ticket", {"identifier": ticket.identifier}
        )
        refused = await client.call_tool("get_usage", {}, raise_on_error=False)

    assert names == {"software_factory_get_ticket"}
    assert fetched.structured_content["title"] == "Add an endpoint"
    assert refused.is_error


async def test_tools_are_hidden_from_a_member_outside_the_apps_team(druks_db, app):
    await Account.get_or_create(druks_db, "admin@example.com")
    member = await Account.get_or_create(druks_db, "member@example.com")
    await Team.create(druks_db, name="Notes", member_ids=[], apps=["field_notes"])
    _, token = await PersonalAccessToken.create(
        druks_db,
        account_id=member.id,
        name="notes",
        allowed_tools=["field_notes_jot_note"],
    )

    async with live(app), _client(app, token) as client:
        names = {tool.name for tool in await client.list_tools()}
        refused = await client.call_tool(
            "field_notes_jot_note", {"body": "Hidden note"}, raise_on_error=False
        )

    assert "field_notes_jot_note" not in names
    assert refused.is_error


async def test_board_ticket_tools_follow_the_tracker_setting(app, pat_token):
    project = await Project.create(name="Acme")
    repo = await ProjectRepo.create(project_id=project.id, full_name="acme/widget")
    ticket = await Ticket.create(project_repo=repo, title="Add an endpoint")

    async with live(app), _client(app, pat_token) as client:
        on_linear = {tool.name for tool in await client.list_tools()}
        refused = await client.call_tool(
            "software_factory_get_ticket",
            {"identifier": ticket.identifier},
            raise_on_error=False,
        )
        await SoftwareFactory.override_setting("tracker", "druks")
        on_druks = {tool.name for tool in await client.list_tools()}
        fetched = await client.call_tool(
            "software_factory_get_ticket", {"identifier": ticket.identifier}
        )

    assert _BOARD_TOOLS.isdisjoint(on_linear)
    assert refused.is_error
    assert _BOARD_TOOLS.issubset(on_druks)
    assert fetched.structured_content["title"] == "Add an endpoint"


async def test_a_bot_key_calls_its_tool_for_the_person_in_its_conversation(
    druks_db, app, pat_token
):
    owner = await Account.create_for_bot(druks_db, AccountKind.BOT)
    connection = await VaultSecret.store(
        druks_db,
        SecretKind.SESSION,
        WAHA_AUDIENCE,
        secrets={"key": "one"},
        account_id=owner.id,
    )
    conversation = await Conversation.get_or_create_for_user(
        druks_db,
        connection,
        owner.id,
        source=ConversationSource.WHATSAPP,
        user_id="41700000001@c.us",
        user_name="Ana",
        user_phone="",
        thread_id="",
    )
    _, token = await PersonalAccessToken.create(
        druks_db, account_id=owner.id, name="bot", allowed_tools=["field_notes_jot_note"]
    )

    headers = {CONVERSATION_HEADER: conversation.id}
    async with live(app), _client(app, token, headers=headers) as client:
        names = {tool.name for tool in await client.list_tools()}
        jotted = await client.call_tool("field_notes_jot_note", {"body": "The gate sticks."})
    async with live(app), _client(app, pat_token) as client:
        toolkit = {tool.name for tool in await client.list_tools()}

    assert names == {"field_notes_jot_note"}
    assert (await Note.get(id=jotted.structured_content["id"])).body == "Ana: The gate sticks."
    assert "field_notes_jot_note" not in toolkit


async def test_a_browser_key_lists_the_browser_tools_only(druks_db, app, account, pat_token):
    _, token = await PersonalAccessToken.create(
        druks_db, account_id=account.id, name="browser", allowed_tools=list(BROWSER_TOOLS)
    )

    async with live(app), _client(app, token) as client:
        names = {tool.name for tool in await client.list_tools()}
    async with live(app), _client(app, pat_token) as client:
        toolkit = {tool.name for tool in await client.list_tools()}

    assert names == set(BROWSER_TOOLS)
    # A person's key lists them too, with the one that only a Chat turn calls.
    assert toolkit & {*names, "browser_sign_in"} == {*names, "browser_sign_in"}


@pytest.mark.parametrize(
    ("operation_id", "docstring", "message"),
    [
        (None, "Start a review.", "explicit operation_id"),
        ("review_start", None, "docstring"),
    ],
)
def test_invalid_app_agent_route_stops_boot(operation_id, docstring, message):
    api = FastAPI()
    router = APIRouter()

    async def endpoint():
        pass

    endpoint.__doc__ = docstring
    router.add_api_route(
        "/reviews",
        endpoint,
        methods=["POST"],
        operation_id=operation_id,
        tags=["agent"],
    )
    api.include_router(router, prefix="/api/apps/software_factory", tags=["software_factory"])

    with pytest.raises(InvalidAgentToolError, match=message):
        create_mcp_app(api)


def test_derived_operation_id_collision_stops_boot():
    # software_factory's unprefixed 'scan' derives to 'software_factory_scan', and another
    # route that is no tool claims that id itself. Druks refuses the clash.
    api = FastAPI()
    router = APIRouter()

    async def scan():
        """Scan the review target."""

    async def software_factory_scan():
        """Re-run the review scan."""

    router.add_api_route("/scans", scan, methods=["POST"], operation_id="scan", tags=["agent"])
    router.add_api_route(
        "/rescans",
        software_factory_scan,
        methods=["POST"],
        operation_id="software_factory_scan",
    )
    api.include_router(router, prefix="/api/apps/software_factory", tags=["software_factory"])

    with pytest.raises(InvalidAgentToolError, match="collides with existing operation id"):
        create_mcp_app(api)


class Shop(App):
    name = "mcp_shop"
    package = ""


class ShopStartX(App):
    name = "mcp_shop_start_x"
    package = ""


def test_two_tools_with_one_name_stop_boot(monkeypatch):
    # The app prefix makes the same name twice: mcp_shop + start_x_start_y and
    # mcp_shop_start_x + start_y. A key that names one of them would reach both routes.
    monkeypatch.setattr(server, "iter_apps", lambda: [Shop, ShopStartX])
    api = FastAPI()
    for app_name, operation_id in (
        ("mcp_shop", "start_x_start_y"),
        ("mcp_shop_start_x", "start_y"),
    ):
        router = APIRouter()

        async def start():
            """Start the work."""

        router.add_api_route(
            "/start", start, methods=["POST"], operation_id=operation_id, tags=["agent"]
        )
        api.include_router(router, prefix=f"/api/apps/{app_name}", tags=[app_name])

    message = (
        "POST /api/apps/mcp_shop_start_x/start: its tool name 'mcp_shop_start_x_start_y' is also "
        "the tool name of POST /api/apps/mcp_shop/start"
    )
    with pytest.raises(InvalidAgentToolError, match=re.escape(message)):
        create_mcp_app(api)


def _served_operation_id(schema: dict, path: str) -> str:
    return schema["paths"][path]["post"]["operationId"]


@pytest.mark.parametrize(
    ("operation_id", "expected"),
    [
        ("scan", "software_factory_scan"),  # an unprefixed id gains its owner's prefix
        # an already-prefixed id passes through, never doubled
        ("software_factory_scan", "software_factory_scan"),
    ],
)
async def test_app_agent_route_derives_the_namespaced_tool(
    druks_db, pat_token, operation_id, expected
):
    # A test agent route that the installed software_factory app owns. The app tag that
    # the loader stamps names the owner, as on a real router. The endpoint mounts the
    # same /mcp Route and MCP lifespan as the real app, so tools/list resolves in-process.
    held: dict[str, object] = {}

    @asynccontextmanager
    async def lifespan(scope_app):
        async with held["mcp"].lifespan(scope_app):
            yield

    api = FastAPI(lifespan=lifespan)
    router = APIRouter()

    async def endpoint():
        """Scan the review target."""

    router.add_api_route(
        "/scans", endpoint, methods=["POST"], operation_id=operation_id, tags=["agent"]
    )
    api.include_router(router, prefix="/api/apps/software_factory", tags=["software_factory"])

    mcp = create_mcp_app(api)
    held["mcp"] = mcp
    api.router.routes.append(
        Route("/mcp", mcp, methods=["POST", "DELETE"], include_in_schema=False)
    )

    # The document the provider consumed and every later regeneration carry the
    # derived id, not the bare one the author declared.
    assert _served_operation_id(api.openapi(), "/api/apps/software_factory/scans") == expected
    api.openapi_schema = None
    assert _served_operation_id(api.openapi(), "/api/apps/software_factory/scans") == expected

    async with live(api), _client(api, pat_token) as client:
        tools = {tool.name for tool in await client.list_tools()}

    assert expected in tools
    if operation_id != expected:
        assert operation_id not in tools


async def test_claims_resolve_the_calling_account(app, druks_db):
    # get_usage must answer as the token's account — the forwarded bearer.
    mine = await Account.get_or_create(druks_db, "op@example.com")
    theirs = await Account.get_or_create(druks_db, "peer@example.com")
    _, my_token = await PersonalAccessToken.create(druks_db, account_id=mine.id, name="mine")
    _, their_token = await PersonalAccessToken.create(druks_db, account_id=theirs.id, name="theirs")
    await connect_provider(OpenAiProvider, {})
    druks_db.add(
        UsageScrape(
            provider="openai",
            account_id=mine.id,
            scraped_at=datetime.now(UTC),
            five_hour_percent_left=42,
        )
    )
    await druks_db.flush()

    async with live(app), _client(app, my_token) as client:
        usage = (await client.call_tool("get_usage", {})).structured_content
    codex = next(provider for provider in usage["providers"] if provider["id"] == "openai")
    assert codex["fiveHourPercentLeft"] == 42

    async with live(app), _client(app, their_token) as client:
        usage = (await client.call_tool("get_usage", {})).structured_content
    codex = next(provider for provider in usage["providers"] if provider["id"] == "openai")
    # ast-grep-ignore: rule-2 — zero means an exhausted quota, not an absent scrape.
    assert codex["fiveHourPercentLeft"] is None


async def test_gate_cycle_reads_answers_and_reports_stale_rounds(
    app, pat_token, druks_db, resume_spy
):
    item = await make_test_note()
    run = await seed_note_run(
        druks_db,
        note=item,
        state="parked",
        input_gate="review",
        input_request=dict(_IN_APP_ASK),
    )
    run.input_requested_at = datetime.now(UTC)
    await druks_db.flush()

    async with live(app), _client(app, pat_token) as client:
        gate = (await client.call_tool("get_gate", {"run": run.id})).structured_content
        assert gate["run"] == run.id
        assert gate["ask"]["controls"] == _IN_APP_ASK["controls"]

        stale = await _call_error(
            client,
            "answer_gate",
            {"run": run.id, "parkedAt": "2020-01-01T00:00:00+00:00", "control": "approve"},
        )
        assert stale["code"] == "GATE_ROUND_STALE"
        assert stale["retryable"] is True

        answered = (
            await client.call_tool(
                "answer_gate",
                {"run": run.id, "parkedAt": gate["parkedAt"], "control": "approve"},
            )
        ).structured_content
        assert answered["result"] == "answered"
        assert answered["message"] == f"**{item.key}** approved."
        assert resume_spy == [
            {
                "id": run.id,
                "action": "approve",
                "answers": {},
                "note": "",
                "answered_by": "op@example.com",
            }
        ]

        run.answer_parked_at = run.input_requested_at
        await druks_db.flush()
        repeat = (
            await client.call_tool(
                "answer_gate",
                {"run": run.id, "parkedAt": gate["parkedAt"], "control": "approve"},
            )
        ).structured_content
        assert repeat["result"] == "already_answered"

        missing = await _call_error(
            client,
            "answer_gate",
            {"run": "no-such-run", "parkedAt": gate["parkedAt"], "control": "approve"},
        )
        assert missing["code"] == "RUN_NOT_FOUND"

        external_item = await make_test_note()
        external = await seed_note_run(
            druks_db,
            note=external_item,
            state="parked",
            input_gate="review",
            input_request={"presentation": "external"},
        )
        external.input_requested_at = datetime.now(UTC)
        await druks_db.flush()
        gate = (await client.call_tool("get_gate", {"run": external.id})).structured_content
        assert gate["ask"]["presentation"] == "external"
        unanswerable = await _call_error(
            client,
            "answer_gate",
            {"run": external.id, "parkedAt": gate["parkedAt"], "control": "approve"},
        )
    assert unanswerable["code"] == "GATE_NOT_ANSWERABLE"


async def test_a_gate_that_a_newer_run_closed_says_that_a_newer_run_started(
    app, pat_token, druks_db, resume_spy
):
    answered_round = datetime.now(UTC) - timedelta(hours=1)
    superseded = await seed_note_run(
        druks_db, state="cancelled", failure="A newer run replaced this run."
    )
    superseded.input_requested_at = datetime.now(UTC)
    superseded.answer_parked_at = answered_round
    stopped = await seed_note_run(druks_db, state="cancelled", failure="wrong branch")
    await druks_db.flush()
    answer = {
        "run": superseded.id,
        "parkedAt": superseded.input_requested_at.isoformat(),
        "control": "approve",
    }

    async with live(app), _client(app, pat_token) as client:
        read = await _call_error(client, "get_gate", {"run": superseded.id})
        late = await _call_error(client, "answer_gate", answer)
        repeat = (
            await client.call_tool(
                "answer_gate", {**answer, "parkedAt": answered_round.isoformat()}
            )
        ).structured_content
        other = await _call_error(client, "get_gate", {"run": stopped.id})

    assert (
        read
        == late
        == {
            "code": "GATE_NOT_OPEN",
            "message": "A newer run replaced this run.",
            "retryable": False,
        }
    )
    # The answer of an earlier question of the run has its receipt.
    assert repeat["result"] == "already_answered"
    assert other["message"] == f"Run {stopped.id} is not parked on a gate."
    assert resume_spy == []


async def test_get_agent_call_serves_bounded_tails(app, pat_token, druks_db):
    call = await seed_note_agent_run()
    call_dir = call.call_dir
    call_dir.mkdir(parents=True, exist_ok=True)
    (call_dir / "stdout.jsonl").write_bytes(b"s" * 20480)
    (call_dir / "stderr.log").write_bytes(b"e" * 10240)
    await finish_agent_run(call, last_error="boom " * 100)
    await Artifact.record(
        druks_db,
        call_dir=call_dir,
        call_id=call.id,
        kind="markdown",
        title="Out",
        content="a" * 10240,
        event={},
    )

    async with live(app), _client(app, pat_token) as client:
        detail = (await client.call_tool("get_agent_call", {"call": call.id})).structured_content
        assert detail["run"] == call.run_id
        assert len(detail["transcript"].encode()) <= 8 * 1024
        assert len(detail["stderr"].encode()) <= 4 * 1024
        assert len(detail["artifact"]["content"].encode()) <= 4 * 1024
        assert _wire_size(detail) <= 20 * 1024

        error = await _call_error(client, "get_agent_call", {"call": "missing"})
    assert error == {
        "code": "AGENT_CALL_NOT_FOUND",
        "message": "No agent call missing.",
        "retryable": False,
    }


async def test_get_agent_call_refuses_a_member_outside_the_apps_team(druks_db, app):
    await Account.get_or_create(druks_db, "admin@example.com")
    member = await Account.get_or_create(druks_db, "member@example.com")
    await Team.create(druks_db, name="Notes", member_ids=[], apps=["field_notes"])
    _, token = await PersonalAccessToken.create(druks_db, account_id=member.id, name="agent")
    call = await seed_note_agent_run()

    async with live(app), _client(app, token) as client:
        error = await _call_error(client, "get_agent_call", {"call": call.id})

    assert error["code"] == "HTTP_403"


async def test_every_tool_failure_answers_the_agent_route_shape(app, pat_token):
    async with live(app), _client(app, pat_token) as client:
        invalid = await _call_error(client, "get_agent_call", {"id": "abc"})
        unsendable = await _call_error(client, "get_agent_call", {"call": ".."})
        refused = await _call_error(client, "chat_read_thread", {})
        unasked = await _call_error(
            client, "chat_ask", {"question": "Which one?", "choices": [{"label": "Only one"}]}
        )
        unanswerable = await _call_error(client, "chat_ask", {"question": "Which one?"})
    assert invalid == {
        "code": "INVALID_TOOL_ARGUMENTS",
        "message": (
            "get_agent_call: unknown argument 'id'; missing argument 'call'. "
            "Call it with the arguments its input schema declares."
        ),
        "retryable": False,
    }
    assert unsendable == {
        "code": "INVALID_TOOL_ARGUMENTS",
        "message": (
            "get_agent_call: Path parameter 'call' cannot contain dot segments. "
            "Call it with the arguments its input schema declares."
        ),
        "retryable": False,
    }
    assert refused == {
        "code": "HTTP_409",
        "message": "This tool reads a channel conversation's thread. Call it from one.",
        "retryable": False,
    }
    assert unasked == {
        "code": "HTTP_422",
        "message": "Give two to four choices.",
        "retryable": False,
    }
    assert unanswerable == {
        "code": "HTTP_422",
        "message": "Give choices or fields. Give only one of them.",
        "retryable": False,
    }


def test_a_null_passes_only_for_an_argument_whose_schema_accepts_null():
    parameters = {
        "properties": {
            "note": {"anyOf": [{"type": "string"}, {"type": "null"}]},
            "owner": {"$ref": "#/$defs/Owner"},
            "title": {"type": "string"},
            "count": {"type": "integer"},
        },
        "required": ["note", "owner", "title"],
        "$defs": {"Owner": {"anyOf": [{"type": "string"}, {"type": "null"}]}},
    }

    check_arguments("edit", parameters, {"note": None, "owner": None, "title": "", "count": 0})
    with pytest.raises(InvalidToolArguments) as refusal:
        check_arguments("edit", parameters, {"note": None, "title": None, "count": None})

    assert str(refusal.value) == (
        "edit: missing argument 'owner'; argument 'count' cannot be null; "
        "argument 'title' cannot be null. Call it with the arguments its input schema declares."
    )


async def test_cancel_run_is_destructive_but_repeatable(app, pat_token, druks_db, monkeypatch):
    cancels = []

    async def _spy(self, *, failure, from_conversation_id, is_operator_stop):
        cancels.append({"id": self.id, "failure": failure})

    monkeypatch.setattr(Run, "cancel", _spy)
    item = await make_test_note()
    active = await seed_note_run(druks_db, note=item, state="running")
    done_item = await make_test_note()
    done = await seed_note_run(druks_db, note=done_item, state="finished")
    cancelled_item = await make_test_note()
    already_cancelled = await seed_note_run(druks_db, note=cancelled_item, state="cancelled")

    async with live(app), _client(app, pat_token) as client:
        cancelled = (
            await client.call_tool("cancel_run", {"run": active.id, "reason": "wrong branch"})
        ).structured_content
        assert cancelled == {"run": active.id, "result": "cancelled"}
        assert cancels == [{"id": active.id, "failure": "wrong branch"}]

        repeat = (
            await client.call_tool("cancel_run", {"run": already_cancelled.id, "reason": "again"})
        ).structured_content
        assert repeat["result"] == "already_cancelled"

        terminal = await _call_error(client, "cancel_run", {"run": done.id, "reason": "too late"})
        assert terminal["code"] == "RUN_NOT_ACTIVE"

        # A blank reason dies at route validation (422), before the service.
        blank = await _call_error(client, "cancel_run", {"run": active.id, "reason": ""})
    assert blank == {
        "code": "VALIDATION_ERROR",
        "message": "reason: String should have at least 1 character",
        "retryable": False,
    }
    assert cancels == [{"id": active.id, "failure": "wrong branch"}]


async def test_software_factory_start_embeds_the_typed_ticket_error(
    app, pat_token, druks_db, monkeypatch
):
    class _UnknownTicketTracker:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        async def get_ticket(self, key):
            raise UnknownTicketError(key, "Linear")

        async def aclose(self):
            pass

    async def _get_tracker(cls, source=None):
        return _UnknownTicketTracker()

    monkeypatch.setattr(SoftwareFactory, "get_tracker", classmethod(_get_tracker))

    async with live(app), _client(app, pat_token) as client:
        error = await _call_error(
            client, "software_factory_start", {"ticket": "ENG-9999", "repo": "acme/app"}
        )

    assert error == {
        "code": "TICKET_NOT_FOUND",
        "message": "ENG-9999 doesn't exist in Linear",
        "retryable": False,
    }


async def test_software_factory_start_opens_the_build_in_the_calling_chat(
    app, account, druks_db, monkeypatch
):
    # Druks calls the tool from the conversation. The build starts in that call, so the run
    # records the conversation that its park and result go back to.
    project = await Project.create(name="Acme")
    await ProjectRepo.create(project_id=project.id, full_name="acme/app")
    await connect_service(
        "github",
        identity={"app_id": "1", "slug": "druks-operator"},
        secrets={"private_key": "operator-pem", "webhook_secret": "hook-secret"},
    )
    set_endpoint("https://druks.example.com")
    conversation = await Conversation.create(
        druks_db, account_id=account.id, body="!software_factory.start ENG-831 acme/app"
    )

    class _Tracker(Tracker):
        async def get_ticket(self, key):
            return {
                "source": "linear",
                "ticket_id": "issue-uuid",
                "identifier": key,
                "status": "Backlog",
                "title": "Build the agent route",
                "url": f"https://linear.app/acme/issue/{key}",
                "project_name": "acme/app",
                "labels": [],
                "team": "team-1",
                "actor_id": None,
                "assignee_id": None,
                "assignee_email": None,
                "assignee_name": None,
            }

        async def get_status_name(self, key):
            return "Backlog"

        async def set_status(self, key, status):
            pass

        async def aclose(self):
            pass

    async def _get_tracker(cls, source=None):
        return _Tracker(status_names={})

    monkeypatch.setattr(SoftwareFactory, "get_tracker", classmethod(_get_tracker))
    monkeypatch.setattr(Build, "start", classmethod(_START_WORKFLOW))

    async with live(app):
        await chat.deliver_pending(druks_db, conversation)

    [run] = await druks_db.scalars(select(Run))
    assert run.conversation_id == conversation.id
    await druks_db.refresh(conversation, ["messages"])
    *_, reply = conversation.messages
    assert reply.body == f"Build started. [Open the run](https://druks.example.com/runs/{run.id})"


@pytest.mark.parametrize(
    ("age", "answer"),
    [
        (timedelta(), "Write the gist started."),
        (
            timedelta(seconds=1),
            "Write the gist was active already. Druks started nothing new and did not use "
            "the values of this command.",
        ),
    ],
)
async def test_a_command_says_whether_it_started_the_linked_run(
    account, druks_db, monkeypatch, age, answer
):
    set_endpoint("https://druks.example.com")
    run = await seed_note_run(druks_db)
    conversation = await Conversation.create(druks_db, account_id=account.id)
    command = await conversation.create_message(druks_db, "!field_notes.summarize")
    run.created_at = command.created_at - age
    tool = ("field_notes_summarize", {"required": []})
    monkeypatch.setattr(chat, "get_chat_command", AsyncMock(return_value=tool))
    monkeypatch.setattr(chat, "run_tool", AsyncMock(return_value=run.id))
    # The reply names the workflow by its label, which a file can give.
    monkeypatch.setattr(Summarize, "get_label", classmethod(lambda cls: "Write the gist"))

    await chat.deliver_command(druks_db, conversation, command)

    await druks_db.refresh(conversation, ["messages"])
    link = f"https://druks.example.com/runs/{run.id}"
    assert conversation.messages[-1].body == f"{answer} [Open the run]({link})"


@pytest.mark.parametrize("result", ["Done", {"id": "ENG-831", "message": "Saved."}])
async def test_a_command_whose_tool_starts_no_workflow_says_that_it_is_done(
    account, druks_db, monkeypatch, result
):
    conversation = await Conversation.create(druks_db, account_id=account.id)
    command = await conversation.create_message(druks_db, "!tickets.latest")
    tool = ("tickets_latest", {"required": []})
    monkeypatch.setattr(chat, "get_chat_command", AsyncMock(return_value=tool))
    monkeypatch.setattr(chat, "run_tool", AsyncMock(return_value=result))

    await chat.deliver_command(druks_db, conversation, command)

    await druks_db.refresh(conversation, ["messages"])
    assert conversation.messages[-1].body == "`!tickets.latest` is done."


async def test_get_usage_reads_within_budget(app, pat_token):
    async with live(app), _client(app, pat_token) as client:
        usage = (await client.call_tool("get_usage", {})).structured_content
    assert usage["runsToday"] == 0
    assert {provider["id"] for provider in usage["providers"]} >= {"anthropic"}
    assert _wire_size(usage) <= 4 * 1024


async def test_lifespan_composes_the_endpoint_once(app, monkeypatch):
    entered = []
    original = mcp_app.router.lifespan_context

    @asynccontextmanager
    async def counting(scope_app):
        entered.append(1)
        async with original(scope_app):
            yield

    monkeypatch.setattr(mcp_app.router, "lifespan_context", counting)
    async with app.router.lifespan_context(app), asgi_client(app) as client:
        assert (await client.get("/health")).status_code == 200
    assert entered == [1]


async def test_mcp_server_registry_routes_stay_untouched(tmp_path, druks_db):
    app = configure_app_for_test(settings=make_settings(tmp_path))
    async with asgi_client(app) as client:
        listed = await client.get("/api/mcp-servers")
    assert listed.status_code == 200
    # The inbound endpoint never joins the outbound server registry.
    assert "druks" not in {server["name"] for server in listed.json()}


@pytest.mark.parametrize("source", ["page", "github", "workflow", "bot", "bot_admin"])
async def test_a_start_outside_an_operators_agent_turn_needs_no_confirmation(
    source, account, druks_db, monkeypatch
):
    monkeypatch.setattr(Workflow, "start", classmethod(_START_WORKFLOW))
    if source in ("bot", "bot_admin"):
        account = await Account.create_for_bot(druks_db, AccountKind(source))
    conversation = await Conversation.create(druks_db, account_id=account.id)
    if source == "github":
        conversation.source = ConversationSource.GITHUB
    await druks_db.commit()
    token = current_conversation_id.set(conversation.id if source != "page" else None)
    if source == "workflow":
        workflow = Workflow()
        workflow._workflow_id = "parent"
        parent = current_workflow.set(workflow)
    try:
        run_id = await RunTask.start(subject=None, account_id=account.id, task="Check", item=None)
    finally:
        if source == "workflow":
            current_workflow.reset(parent)
        current_conversation_id.reset(token)
    assert await druks_db.get(Run, run_id)


async def test_a_call_from_a_schedule_names_no_chat(account, druks_db, monkeypatch):
    api = FastAPI(dependencies=[Depends(current_conversation)])

    @api.get("/caller", operation_id="get_caller", tags=["agent"])
    async def get_caller(request: Request) -> dict:
        """Return the request headers and the caller of this tool."""
        return {
            "headers": list(request.headers),
            "account_id": current_account_id.get(),
            "scoped_to": current_key_scope.get(),
            "schedule_id": current_schedule_id.get(),
            "conversation_id": current_conversation_id.get(),
        }

    mcp = create_mcp_app(api)
    monkeypatch.setattr("druks.api.server.app", api)
    async with mcp.lifespan(api):
        caller = await server.run_tool(
            druks_db,
            account.id,
            "get_caller",
            {},
            scoped_to="agent:a1",
            allowed_tools=Toolkit.ALL,
            key_name=SCHEDULE_KEY_NAME,
            schedule_id="s1",
        )

    assert CONVERSATION_HEADER.lower() not in caller["headers"]
    assert (caller["account_id"], caller["scoped_to"]) == (account.id, "agent:a1")
    assert (caller["schedule_id"], caller["conversation_id"]) == ("s1", None)


async def test_a_start_from_a_schedule_with_no_chat_needs_no_confirmation(druks_db):
    scope_token = current_key_scope.set("agent:a1")
    schedule_token = current_schedule_id.set("s1")
    try:
        await chat.check_start_confirmation(druks_db, None, question="Start?")
    finally:
        current_schedule_id.reset(schedule_token)
        current_key_scope.reset(scope_token)


async def test_a_start_with_the_key_of_a_box_and_no_chat_and_no_schedule_is_refused(druks_db):
    scope_token = current_key_scope.set("agent:a1")
    try:
        with pytest.raises(StartConfirmationRequired):
            await chat.check_start_confirmation(druks_db, None, question="Start?")
    finally:
        current_key_scope.reset(scope_token)


async def test_run_task_starts_from_a_schedule_with_no_chat(app, account, druks_db, monkeypatch):
    monkeypatch.setattr(Workflow, "start", classmethod(_START_WORKFLOW))
    _, token = await PersonalAccessToken.create(
        druks_db, account_id=account.id, name=SCHEDULE_KEY_NAME, scoped_to="agent:a1"
    )
    schedule_token = current_schedule_id.set("s1")
    try:
        async with asgi_client(app) as client:
            response = await client.post(
                "/api/apps/chat/tasks",
                headers={"Authorization": f"Bearer {token}"},
                json={"task": "Check the release"},
            )
    finally:
        current_schedule_id.reset(schedule_token)

    assert response.status_code == 202
    run = await druks_db.get(Run, response.json())
    assert (run.account_id, run.schedule_id, run.conversation_id) == (account.id, "s1", None)


async def test_a_chat_key_needs_a_chat_and_only_druks_starts_a_run(
    app, account, druks_db, monkeypatch
):
    monkeypatch.setattr(Workflow, "start", classmethod(_START_WORKFLOW))
    conversation = await Conversation.create(druks_db, account_id=account.id, body="Review it")
    _, token = await PersonalAccessToken.create(
        druks_db, account_id=account.id, name="chat", scoped_to=conversation.scoped_to
    )
    await connect_service(
        "github",
        identity={"app_id": "1", "slug": "druks"},
        secrets={"private_key": "test", "webhook_secret": "test"},
    )
    project = await Project.create(name="Acme")
    await ProjectRepo.create(project_id=project.id, full_name="acme/api")
    message = await conversation.get_unanswered_message(druks_db)
    assert await message.mark_delivered(druks_db)
    await druks_db.commit()
    headers = {"Authorization": f"Bearer {token}"}
    path = "/api/apps/software_factory/reviews"
    values = {"repo": "acme/api", "prNumber": 12}
    async with asgi_client(app) as client:
        missing = await client.post(path, headers=headers, json=values)
        assert missing.status_code == 409
        assert "from a chat" in missing.json()["message"]
        headers[CONVERSATION_HEADER] = conversation.id
        refused = await client.post(path, headers=headers, json=values)
        assert refused.status_code == 409
        assert refused.json()["code"] == "START_CONFIRMATION_REQUIRED"
        assert not await get_client().exists(
            chat.unconfirmed_starts_key(conversation.id, message.id)
        )
        started = await server.run_tool(
            druks_db,
            conversation.account_id,
            "software_factory_review",
            values,
            scoped_to=conversation.scoped_to,
            allowed_tools=Toolkit.ALL,
            key_name=CHAT_KEY_NAME,
            conversation_id=conversation.id,
        )
        repeated = await client.post(path, headers=headers, json=values)
    assert repeated.status_code == 409
    [run] = await druks_db.scalars(select(Run))
    assert run.id == started


async def _start_turn(druks_db, account) -> tuple[Conversation, dict[str, str]]:
    """A chat whose turn goes on, and the headers of a request of its agent."""
    conversation = await Conversation.create(druks_db, account_id=account.id, body="Build it")
    message = await conversation.get_unanswered_message(druks_db)
    assert await message.mark_delivered(druks_db)
    await druks_db.commit()
    _, token = await PersonalAccessToken.create(
        druks_db, account_id=account.id, name="chat", scoped_to=conversation.scoped_to
    )
    await druks_db.commit()
    headers = {"Authorization": f"Bearer {token}", CONVERSATION_HEADER: conversation.id}
    return conversation, headers


async def test_a_chat_asks_before_its_agent_moves_a_ticket_that_starts_a_build(
    app, account, druks_db, monkeypatch
):
    """The worker starts the build after the request, and nobody can confirm it there."""
    dispatched = []

    async def dispatch(cls, *, ticket, **_):
        dispatched.append((ticket["identifier"], current_conversation_id.get()))

    monkeypatch.setattr(Build, "dispatch", classmethod(dispatch))
    await SoftwareFactory.override_setting("tracker", "druks")
    project = await Project.create(name="Acme")
    repo = await ProjectRepo.create(project_id=project.id, full_name="acme/api")
    ticket = await Ticket.create(project_repo=repo, title="Add an endpoint")
    read_status = select(Ticket.status).where(Ticket.id == ticket.id)
    conversation, headers = await _start_turn(druks_db, account)

    async with asgi_client(app) as client:
        refused = await client.post(
            f"/api/apps/software_factory/tickets/{ticket.identifier}/status",
            headers=headers,
            json={"status": "ready_for_agent"},
        )
    assert refused.status_code == 409
    assert refused.json()["code"] == "START_CONFIRMATION_REQUIRED"
    assert (await druks_db.scalar(read_status), dispatched) == ("backlog", [])

    # The person confirmed, so Druks runs the tool again.
    await server.run_tool(
        druks_db,
        account.id,
        "software_factory_set_status",
        {"identifier": ticket.identifier, "status": "ready_for_agent"},
        scoped_to=conversation.scoped_to,
        allowed_tools=Toolkit.ALL,
        key_name=CHAT_KEY_NAME,
        conversation_id=conversation.id,
    )

    assert await druks_db.scalar(read_status) == "ready_for_agent"
    assert dispatched == [(ticket.identifier, conversation.id)]


async def test_a_chat_asks_before_its_agent_ends_a_ticket_that_another_one_waits_for(
    app, account, druks_db, monkeypatch
):
    dispatched = AsyncMock()
    monkeypatch.setattr(Build, "dispatch", dispatched)
    await SoftwareFactory.override_setting("tracker", "druks")
    project = await Project.create(name="Acme")
    repo = await ProjectRepo.create(project_id=project.id, full_name="acme/api")
    blocker = await Ticket.create(project_repo=repo, title="First")
    waiting = await Ticket.create(project_repo=repo, title="Second")
    await waiting.replace_blockers([blocker])
    path = f"/api/apps/software_factory/tickets/{blocker.identifier}/status"
    read_status = select(Ticket.status).where(Ticket.id == blocker.id)
    _, headers = await _start_turn(druks_db, account)

    async with asgi_client(app) as client:
        # The ticket that waits is in the backlog, so nothing starts.
        for status in ("done", "in_progress"):
            moved = await client.post(path, headers=headers, json={"status": status})
            assert moved.is_success, moved.text
        waiting.status = Status.READY_FOR_AGENT
        await waiting.save()
        await druks_db.commit()
        refused = await client.post(path, headers=headers, json={"status": "done"})

    assert refused.status_code == 409
    assert refused.json()["code"] == "START_CONFIRMATION_REQUIRED"
    assert await druks_db.scalar(read_status) == "in_progress"
    dispatched.assert_not_awaited()


GREET_FILE = """
apiVersion: druks/v1
kind: Workflow
name: greet-moved-tickets
runs:
  onEvent:
    ticket.transitioned: {when: "{{ event.status == 'In Review' }}"}
steps:
  - {name: greet, run: "true"}
"""


@pytest.mark.parametrize(
    "file",
    [
        GREET_FILE,
        """
apiVersion: druks/v1
kind: App
name: moved_tickets
records:
  - name: Move
    fields:
      - {name: identifier, type: text, key: true}
    saves:
      onEvent:
        ticket.transitioned: {when: "{{ event.status == 'In Review' }}"}
workflows:
  - name: greet_move
    record: Move
    runs: {onRecordAdd: true}
    steps:
      - {name: greet, run: "true"}
""",
    ],
    ids=["onEvent", "onRecordAdd"],
)
async def test_a_chat_asks_before_its_agent_publishes_an_event_that_starts_a_file(
    app, account, druks_db, manifests, file
):
    (manifests / "greets.yaml").write_text(file)
    loader.load_installed_apps()
    await (await druks_db.connection()).run_sync(change_file_tables)
    await SoftwareFactory.override_setting("tracker", "druks")
    project = await Project.create(name="Acme")
    repo = await ProjectRepo.create(project_id=project.id, full_name="acme/api")
    ticket = await Ticket.create(project_repo=repo, title="First")
    path = f"/api/apps/software_factory/tickets/{ticket.identifier}/status"
    read_status = select(Ticket.status).where(Ticket.id == ticket.id)
    _, headers = await _start_turn(druks_db, account)

    async with asgi_client(app) as client:
        moved = await client.post(path, headers=headers, json={"status": "in_progress"})
        assert moved.is_success, moved.text
        refused = await client.post(path, headers=headers, json={"status": "in_review"})

    assert refused.status_code == 409
    assert refused.json()["code"] == "START_CONFIRMATION_REQUIRED"
    assert await druks_db.scalar(read_status) == "in_progress"


async def test_a_chat_asks_for_a_file_that_someone_saved_while_druks_ran(
    app, account, druks_db, manifests, tmp_path
):
    await writer.install(druks_db, app)
    await druks_db.commit()
    await pointer.follow()
    await SoftwareFactory.override_setting("tracker", "druks")
    project = await Project.create(name="Acme")
    repo = await ProjectRepo.create(project_id=project.id, full_name="acme/api")
    ticket = await Ticket.create(project_repo=repo, title="First")
    path = f"/api/apps/software_factory/tickets/{ticket.identifier}/status"
    _, headers = await _start_turn(druks_db, account)

    async with asgi_client(app) as client:
        for status in ("in_review", "in_progress"):
            moved = await client.post(path, headers=headers, json={"status": status})
            assert moved.is_success, moved.text
        (tmp_path / "greets.yaml").write_text(GREET_FILE)
        await ReleaseFiles.install([tmp_path / "greets.yaml"], is_whole=False)
        await pointer.follow()
        refused = await client.post(path, headers=headers, json={"status": "in_review"})

    assert refused.status_code == 409
    assert refused.json()["code"] == "START_CONFIRMATION_REQUIRED"


async def test_the_chat_keeps_the_whole_start_and_rolls_back_its_work(
    app, account, druks_db, monkeypatch, pat_token
):
    monkeypatch.setattr(Workflow, "start", classmethod(_START_WORKFLOW))
    monkeypatch.setattr(Github, "get_app_client", AsyncMock())
    await connect_service(
        "github",
        identity={"app_id": "1", "slug": "druks"},
        secrets={"private_key": "test", "webhook_secret": "test"},
    )
    conversation = await Conversation.create(druks_db, account_id=account.id, body="Review both")
    message = await conversation.get_unanswered_message(druks_db)
    assert await message.mark_delivered(druks_db)
    await druks_db.commit()
    arguments = {"repo": "acme/web", "prNumber": 12, "note": "*Check* [this]"}
    headers = {CONVERSATION_HEADER: conversation.id}
    async with live(app), _client(app, pat_token, headers=headers) as client:
        error = await _call_error(client, "software_factory_review", arguments)
        assert not error["retryable"]
        assert "asks the person" in error["message"]
        await _call_error(client, "software_factory_review", arguments)
        for number in range(9):
            await _call_error(client, "chat_run_task", {"task": f"Check item {number}"})
        full = await _call_error(client, "chat_run_task", {"task": "Check the last item"})
        assert "after the person answers" in full["message"]
    assert not await druks_db.scalar(select(ProjectRepo))
    assert not await druks_db.scalar(select(Run))
    reply = await finish_question(druks_db, conversation, message)
    assert len(reply.unconfirmed_starts) == 10
    assert reply.unconfirmed_starts[0] == {
        "tool": "software_factory_review",
        "arguments": arguments,
    }
    assert reply.unconfirmed_starts[1] == {
        "tool": "chat_run_task",
        "arguments": {"task": "Check item 0"},
    }
    # A new repository starts its profile first. The question still names the review.
    assert reply.question["question"].startswith(
        "One answer is for all 10 of these.\n\nStart **software_factory.review**?\n\n"
    )
    assert r"- Note: \*Check\* \[this\]" in reply.question["question"]
    assert [choice["label"] for choice in reply.question["choices"]] == ["Start", "Not now"]


async def finish_question(session, conversation, message):
    bridge = SimpleNamespace(reply=AsyncMock(return_value=("Please check.", [])))
    await chat.finish_turn(
        session,
        conversation,
        message,
        bridge,
        {
            "status": "replied",
            "harness": "claude",
            "archivePath": "",
            "cost": 0,
            "costBefore": 0,
            "usage": {},
        },
    )
    return await session.scalar(
        select(Message).where(Message.reply_to == message.id, Message.role == MessageRole.ASSISTANT)
    )


async def test_the_schedule_tools_check_each_call_before_saving(app, account, druks_db, pat_token):
    conversation = await Conversation.create(druks_db, account_id=account.id, body="Check releases")
    await druks_db.commit()
    headers = {CONVERSATION_HEADER: conversation.id}
    task = {"tool": "chat_run_task", "arguments": {}, "cron": "0 9 * * *"}
    async with live(app), _client(app, pat_token, headers=headers) as client:
        wrong = await _call_error(
            client,
            "create_schedule",
            {
                **task,
                "for_each": [{"task": "Review"}, {"items": "acme/api"}],
            },
        )
        missing = await _call_error(client, "change_schedule", {**task, "schedule_id": "missing"})
        repeated = await _call_error(
            client,
            "create_schedule",
            {
                **task,
                "for_each": [{"task": "Review"}] * 2,
            },
        )
        too_many = await _call_error(
            client,
            "create_schedule",
            {
                **task,
                "for_each": [{"task": "Review"}] * 101,
            },
        )

    assert "unknown argument 'items'" in wrong["message"]
    assert "missing argument 'task'" in wrong["message"]
    assert "missing argument 'for_each'" in missing["message"]
    assert "Remove it" in repeated["message"]
    assert "100 items" in too_many["message"]


@pytest.fixture
async def schedule_agent(druks_db, account):
    return await Agent.create(
        druks_db,
        owner=account,
        name="Writer",
        description="Writes.",
        instructions="Write.",
        skills=[],
        services=[],
        harness="claude",
        model="anthropic/claude-opus-4-7",
        is_private=True,
    )


@pytest.fixture
async def room_schedule(druks_db, account, schedule_agent):
    schedule = await Schedule.create(
        druks_db,
        account=account,
        agent_id=schedule_agent.id,
        source="slack",
        room_id="C1",
        tool="chat_run_task",
        arguments={"task": "Check the release"},
        cron="0 9 * * *",
        tool_names=["chat_run_task"],
    )
    await druks_db.commit()
    return schedule


async def test_create_schedule_with_a_room_stores_the_room_and_makes_no_conversation(
    app, account, druks_db, monkeypatch, pat_token, schedule_agent
):
    monkeypatch.setattr(
        SlackChannel, "check_room", AsyncMock(return_value={"id": "C1", "name": "eng"})
    )
    monkeypatch.setattr(SlackChannel, "list_channel_names", AsyncMock(return_value={"C1": "eng"}))
    monkeypatch.setattr("druks.schedules.service.apply_schedule", AsyncMock())
    monkeypatch.setattr("druks.durable.engine.list_schedules", AsyncMock(return_value=[]))
    conversation = await Conversation.create(
        druks_db, account_id=account.id, body="Check releases", agent_id=schedule_agent.id
    )
    message = await conversation.get_unanswered_message(druks_db)
    assert await message.mark_delivered(druks_db)
    await druks_db.commit()
    count = select(func.count()).select_from(Conversation)
    before = await druks_db.scalar(count)
    daily = {"tool": "chat_run_task", "arguments": {"task": "Check releases"}, "cron": "0 9 * * *"}
    headers = {CONVERSATION_HEADER: conversation.id}
    async with live(app), _client(app, pat_token, headers=headers) as client:
        await _call_error(client, "create_schedule", {**daily, "room": "#eng"})
        reply = await finish_question(druks_db, conversation, message)
        assert "Reports in: #eng" in reply.question["question"]
        yes = await conversation.create_message(druks_db, "yes")
        await chat.deliver_start(druks_db, conversation, yes)
        [schedule] = await druks_db.scalars(select(Schedule))
        assert (schedule.source, schedule.room_id, schedule.conversation_id) == (
            "slack",
            "C1",
            None,
        )
        assert schedule.agent_id == conversation.agent_id
        assert await druks_db.scalar(count) == before
        assert await yes.mark_delivered(druks_db)
        await druks_db.commit()
        await _call_error(
            client, "change_schedule", {**daily, "schedule_id": schedule.id, "for_each": []}
        )
        changed = await finish_question(druks_db, conversation, yes)
        assert "Reports in: #eng" in changed.question["question"]


async def test_a_schedule_in_a_chat_keeps_its_chat(
    app, account, druks_db, monkeypatch, pat_token, schedule_agent
):
    monkeypatch.setattr("druks.schedules.service.apply_schedule", AsyncMock())
    monkeypatch.setattr("druks.durable.engine.list_schedules", AsyncMock(return_value=[]))
    conversation = await Conversation.create(
        druks_db, account_id=account.id, agent_id=schedule_agent.id
    )
    headers = {"Authorization": f"Bearer {pat_token}", CONVERSATION_HEADER: conversation.id}
    async with asgi_client(app) as client:
        with confirmed_start():
            response = await client.post(
                "/api/schedules",
                headers=headers,
                json={"tool": "list_schedules", "arguments": {}, "cron": "0 9 * * *"},
            )
    schedule = await druks_db.get(Schedule, response.json()["id"])
    assert (schedule.conversation_id, schedule.room_id) == (conversation.id, None)
    assert schedule.agent_id == conversation.agent_id


async def test_the_due_time_of_a_room_schedule_calls_its_tool_with_no_chat(
    account, schedule_agent, room_schedule, monkeypatch
):
    run_tool = AsyncMock()
    monkeypatch.setattr("druks.schedules.service.run_tool", run_tool)
    account_token = current_account_id.set(account.id)
    scope_token = current_key_scope.set(f"agent:{schedule_agent.id}")
    try:
        await call_tool(room_schedule.id)
    finally:
        current_key_scope.reset(scope_token)
        current_account_id.reset(account_token)

    run_tool.assert_awaited_once()
    assert run_tool.await_args.args[1] == account.id
    assert run_tool.await_args.kwargs["conversation_id"] is None
    assert run_tool.await_args.kwargs["scoped_to"] == f"agent:{schedule_agent.id}"
    assert run_tool.await_args.kwargs["allowed_tools"] == Toolkit.ALL
    assert run_tool.await_args.kwargs["schedule_id"] == room_schedule.id


async def test_a_skipped_call_of_a_room_schedule_tells_only_its_owner(
    druks_db, account, room_schedule, monkeypatch
):
    set_endpoint("https://druks.example.com")
    post = AsyncMock()
    monkeypatch.setattr(SlackChannel, "send_reply", post)

    assert not await report_skip(room_schedule.id, "Access denied.")

    [notice] = await druks_db.scalars(select(Notification))
    assert (notice.account_id, notice.conversation_id) == (account.id, None)
    assert notice.body == REFUSED_MESSAGE.format(tool=room_schedule.tool, reason="Access denied.")
    assert notice.deep_link == f"https://druks.example.com/agents/{room_schedule.agent_id}"
    post.assert_not_awaited()


async def test_a_schedule_calls_its_tool_as_its_owner_from_its_chat(
    app, account, druks_db, monkeypatch, pat_token
):
    monkeypatch.setattr(Workflow, "start", classmethod(_START_WORKFLOW))
    apply = AsyncMock()
    monkeypatch.setattr("druks.schedules.service.apply_schedule", apply)
    monkeypatch.setattr("druks.durable.engine.list_schedules", AsyncMock(return_value=[]))
    inputs = []

    async def enqueue(session, options, subject, input_):
        inputs.append(input_)
        return await enqueue_in_transaction(session, options, subject, input_)

    monkeypatch.setattr("druks.workflows.enqueue_in_transaction", enqueue)
    conversation = await Conversation.create(druks_db, account_id=account.id, body="Nudge me")
    message = await conversation.get_unanswered_message(druks_db)
    assert await message.mark_delivered(druks_db)
    await druks_db.commit()
    daily = {
        "tool": "chat_run_task",
        "arguments": {"task": "Check the release"},
        "for_each": [{"item": "acme/api"}],
        "cron": "0 9 * * *",
    }
    headers = {CONVERSATION_HEADER: conversation.id}
    async with live(app), _client(app, pat_token, headers=headers) as client:
        await _call_error(client, "create_schedule", daily)
        apply.assert_not_awaited()
        assert not await druks_db.scalar(select(Schedule))
        reply = await finish_question(druks_db, conversation, message)
        text = reply.question["question"]
        for part in (
            "Start this schedule?",
            "Check the release",
            "acme/api",
            "09:00",
            daily["cron"],
        ):
            assert part in text
        yes = await conversation.create_message(druks_db, "yes")
        await chat.deliver_start(druks_db, conversation, yes)
        apply.assert_awaited_once()
        [schedule] = await druks_db.scalars(select(Schedule))
        assert await yes.mark_delivered(druks_db)
        await druks_db.commit()
        await _call_error(
            client, "change_schedule", {**daily, "schedule_id": schedule.id, "cron": "0 8 * * *"}
        )
        changed = await finish_question(druks_db, conversation, yes)
        assert "Start the changed schedule?" in changed.question["question"]
        apply.assert_awaited_once()
        await call_tool(schedule.id, schedule.for_each[0])

    [run] = await druks_db.scalars(select(Run))
    assert run.schedule_item == {"item": "acme/api"}
    assert (run.conversation_id, run.account_id, run.schedule_id) == (
        conversation.id,
        account.id,
        schedule.id,
    )
    # The person who made the schedule stands behind its run.
    [input_] = inputs
    assert _UNATTENDED_INPUT_KEY not in input_


async def test_a_schedule_whose_tool_refuses_the_call_says_why(app, account, druks_db):
    conversation = await Conversation.create(druks_db, account_id=account.id, body="Stop it")
    schedule = await Schedule.create(
        druks_db,
        account=account,
        agent_id=conversation.agent_id,
        conversation_id=conversation.id,
        tool="cancel_run",
        arguments={"run": "no-such-run", "reason": "Not needed"},
        cron="0 9 * * *",
        tool_names=["cancel_run"],
    )
    await druks_db.commit()

    async with live(app):
        with pytest.raises(ScheduleSkipped, match="no-such-run"):
            await call_tool(schedule.id)


async def test_a_schedule_acts_only_in_the_chats_of_its_box(app, account, druks_db, schedule_agent):
    conversation = await Conversation.create(
        druks_db, account_id=account.id, body="Nudge them", agent_id=schedule_agent.id
    )
    bot_chat = await Conversation.create(druks_db, account_id=account.id, body="Hi")
    schedule = await Schedule.create(
        druks_db,
        account=account,
        agent_id=conversation.agent_id,
        conversation_id=conversation.id,
        tool="chat_create_reminder",
        arguments={"body": "Planted", "delay_seconds": 60, "conversation_id": bot_chat.id},
        cron="0 9 * * *",
        tool_names=["chat_create_reminder"],
    )
    await druks_db.commit()

    async with live(app):
        with pytest.raises(ScheduleSkipped, match="Conversation not found"):
            await call_tool(schedule.id)

    assert not await Reminder.list_for_account(druks_db, account.id)


async def test_a_schedule_whose_agent_no_longer_answers_its_owner_says_why(account, druks_db):
    owner = await Account.get_or_create(druks_db, "ana@example.com")
    agent = await Agent.create(
        druks_db,
        owner=owner,
        name="Reviewer",
        description="Reviews pull requests.",
        instructions="Review the pull request.",
        skills=[],
        services=[],
        harness="claude",
        model="anthropic/claude-opus-4-7",
        is_private=True,
    )
    conversation = await Conversation.create(
        druks_db, account_id=account.id, body="Nudge me", agent_id=agent.id
    )
    schedule = await Schedule.create(
        druks_db,
        account=account,
        agent_id=conversation.agent_id,
        conversation_id=conversation.id,
        tool="chat_create_reminder",
        arguments={"body": "Stand up", "delay_seconds": 60},
        cron="0 9 * * *",
        tool_names=["chat_create_reminder"],
    )
    await druks_db.commit()
    refusal = PRIVATE_AGENT_MESSAGE.format(owner="ana@example.com")

    assert not await report_skip(schedule.id, refusal)
    notice = await druks_db.scalar(
        select(Message).where(
            Message.conversation_id == conversation.id, Message.role == MessageRole.ASSISTANT
        )
    )
    assert notice.body == REFUSED_MESSAGE.format(tool="chat_create_reminder", reason=refusal)
    with pytest.raises(ScheduleSkipped, match=re.escape(refusal)):
        await call_tool(schedule.id)


async def test_an_app_file_gives_its_action_tools_to_the_accounts_that_can_use_the_app(
    manifests, druks_db, declared_services, monkeypatch
):
    # Each test takes an app name of its own, because Python keeps a class after the test.
    vendors = (Path(__file__).parent / "vendor-review.yaml").read_text()
    (manifests / "vendor-tools.yaml").write_text(vendors.replace("vendor_review", "vendor_tools"))
    shutil.copy(Path(__file__).parent / "mailgun.yaml", manifests)
    loader.load_installed_apps()
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    member = await Account.get_or_create(druks_db, "member@example.com")
    await Team.create(druks_db, name="Vendors", member_ids=[], apps=["vendor_tools"])
    _, admin_token = await PersonalAccessToken.create(druks_db, account_id=admin.id, name="a")
    _, member_token = await PersonalAccessToken.create(druks_db, account_id=member.id, name="m")
    held: dict[str, object] = {}

    @asynccontextmanager
    async def lifespan(scope_app):
        async with held["mcp"].lifespan(scope_app):
            yield

    api = FastAPI(lifespan=lifespan)
    loader.load(api)
    held["mcp"] = create_mcp_app(api)
    api.router.routes.append(
        Route("/mcp", held["mcp"], methods=["POST", "DELETE"], include_in_schema=False)
    )

    async with live(api):
        async with _client(api, admin_token) as client:
            tools = {tool.name: tool for tool in await client.list_tools()}
        async with _client(api, member_token) as client:
            hidden = {tool.name for tool in await client.list_tools()}

    assert {
        name: tools[name].description
        for name in [
            "vendor_tools_add_vendor",
            "vendor_tools_edit_vendor",
            "vendor_tools_remove_vendor",
            "vendor_tools_list_vendor",
            "vendor_tools_list_plan",
            "vendor_tools_start_research_vendor",
            "vendor_tools_start_shortlist",
        ]
    } == {
        "vendor_tools_add_vendor": (
            "Add a Vendor. A company whose plans the team compares. The add starts: "
            "research_vendor."
        ),
        "vendor_tools_edit_vendor": "Edit a Vendor. A company whose plans the team compares.",
        "vendor_tools_remove_vendor": "Remove a Vendor. A company whose plans the team compares.",
        "vendor_tools_list_vendor": (
            "List the rows of Vendor. A company whose plans the team compares."
        ),
        "vendor_tools_list_plan": "List the rows of Plan.",
        "vendor_tools_start_research_vendor": (
            "Start research_vendor on a Vendor. Inputs: subject, from, count, brief."
        ),
        "vendor_tools_start_shortlist": "Start shortlist on a Buyer.",
    }
    assert {
        tools[name].inputSchema["properties"]["count"]["description"]
        for name in ["vendor_tools_add_vendor", "vendor_tools_start_research_vendor"]
    } == {"How many plans to read."}
    assert "vendor_tools_add_vendor" not in hidden
    monkeypatch.setattr("druks.api.server.app", api)
    name = "vendor_tools.shortlist"
    command = await server.get_chat_command(name, admin, Toolkit.ALL)
    assert command[0] == "vendor_tools_start_shortlist"
    assert not await server.get_chat_command(name, member, Toolkit.ALL)
    assert not await server.get_chat_command(name, admin, ("vendor_tools_add_vendor",))
    assert not await server.get_chat_command("vendor_tools.add_vendor", admin, Toolkit.ALL)
    assert tools["vendor_tools_list_vendor"].annotations.read_only_hint
    assert "vendor_tools_list_vendor" not in hidden


async def _load_vendors(manifests, druks_db, name: str, vendors: str) -> tuple:
    """Load the App file ``vendors`` as the app ``name``. Give the API, its MCP endpoint
    and the table of Vendor."""
    (manifests / f"{name}.yaml").write_text(vendors.replace("vendor_review", name))
    shutil.copy(Path(__file__).parent / "mailgun.yaml", manifests)
    loader.load_installed_apps()
    await (await druks_db.connection()).run_sync(change_file_tables)
    api = FastAPI()
    loader.load(api)
    mcp = create_mcp_app(api)
    api.router.routes.append(
        Route("/mcp", mcp, methods=["POST", "DELETE"], include_in_schema=False)
    )
    return api, mcp, sys.modules[f"druks_manifest_{name}.manifest"].Vendor.__table__


async def test_an_agent_lists_the_rows_of_a_record_with_the_arguments_of_its_tool(
    manifests, druks_db, declared_services, pat_token
):
    vendors = (Path(__file__).parent / "vendor-review.yaml").read_text()
    api, mcp, table = await _load_vendors(manifests, druks_db, "vendor_lists", vendors)
    billing, search = [
        await druks_db.scalar(
            insert(table).values(repo=repo, profile="# Plans", stage="new").returning(table.c.id)
        )
        for repo in ["acme/billing", "acme/search"]
    ]

    async with mcp.lifespan(api), _client(api, pat_token) as client:
        every = (await client.call_tool("vendor_lists_list_vendor", {})).structured_content
        one = await client.call_tool(
            "vendor_lists_list_vendor", {"key": "acme/billing", "limit": 1}
        )

    assert every == {
        "rows": [
            {
                "id": search,
                "key": "acme/search",
                "owner": None,
                "fields": {"repo": "acme/search", "stage": "new"},
            },
            {
                "id": billing,
                "key": "acme/billing",
                "owner": None,
                "fields": {"repo": "acme/billing", "stage": "new"},
            },
        ],
        "next_cursor": None,
    }
    assert one.structured_content["rows"] == [
        {
            "id": billing,
            "key": "acme/billing",
            "owner": None,
            "fields": {"repo": "acme/billing", "profile": "# Plans", "stage": "new"},
        }
    ]


async def test_an_agent_empties_a_field_of_a_row_with_a_null_in_its_edit_tool(
    manifests, druks_db, declared_services, pat_token
):
    vendors = (Path(__file__).parent / "vendor-review.yaml").read_text()
    api, mcp, table = await _load_vendors(
        manifests,
        druks_db,
        "vendor_edits",
        vendors.replace(
            "{name: profile, type: markdown}", "{name: profile, type: markdown, editable: true}"
        ),
    )
    row_id = await druks_db.scalar(
        insert(table)
        .values(repo="acme/billing", profile="# Plans", stage="new")
        .returning(table.c.id)
    )
    stored = []

    async with mcp.lifespan(api), _client(api, pat_token) as client:
        for values in [
            {"stage": None, "profile": "# New"},
            {"stage": "watched"},
            {"profile": None},
        ]:
            await client.call_tool("vendor_edits_edit_vendor", {"row_id": row_id, **values})
            stored.append(
                tuple((await druks_db.execute(select(table.c.stage, table.c.profile))).one())
            )

    assert stored == [(None, "# New"), ("watched", "# New"), ("watched", None)]


async def test_an_edit_tool_refuses_a_null_key_and_writes_no_field(
    manifests, druks_db, declared_services, pat_token
):
    vendors = (Path(__file__).parent / "vendor-review.yaml").read_text()
    api, mcp, table = await _load_vendors(
        manifests,
        druks_db,
        "vendor_keys",
        vendors.replace(
            "type: repository, key: true}", "type: repository, key: true, editable: true}"
        ),
    )
    row_id = await druks_db.scalar(
        insert(table)
        .values(repo="acme/billing", profile="# Plans", stage="new")
        .returning(table.c.id)
    )

    async with mcp.lifespan(api), _client(api, pat_token) as client:
        refused = await _call_error(
            client, "vendor_keys_edit_vendor", {"row_id": row_id, "repo": None, "stage": "watched"}
        )

    assert refused == {
        "code": "INVALID_TOOL_ARGUMENTS",
        "message": (
            "vendor_keys_edit_vendor: argument 'repo' cannot be null. "
            "Call it with the arguments its input schema declares."
        ),
        "retryable": False,
    }
    assert tuple((await druks_db.execute(select(table.c.repo, table.c.stage))).one()) == (
        "acme/billing",
        "new",
    )


WORKFLOW_FILE = """
apiVersion: druks/v1
kind: Workflow
name: {name}
description: Scans the dependencies of a repository.
runs:
  onDemand: {on_demand}
inputs:
  - {{name: ecosystem, type: text, help: The registry of the packages.}}
steps:
  - {{name: scan, run: "true"}}
"""


async def test_each_account_sees_the_start_tool_of_an_on_demand_workflow_file(manifests, druks_db):
    (manifests / "osv-scan-dependencies.yaml").write_text(
        WORKFLOW_FILE.format(name="osv-scan-dependencies", on_demand="true")
    )
    (manifests / "osv-sort-findings.yaml").write_text(
        WORKFLOW_FILE.format(name="osv-sort-findings", on_demand="false")
    )
    loader.load_installed_apps()
    await Account.get_or_create(druks_db, "admin@example.com")
    member = await Account.get_or_create(druks_db, "member@example.com")
    _, token = await PersonalAccessToken.create(druks_db, account_id=member.id, name="m")
    held: dict[str, object] = {}

    @asynccontextmanager
    async def lifespan(scope_app):
        async with held["mcp"].lifespan(scope_app):
            yield

    api = FastAPI(lifespan=lifespan)
    loader.load(api)
    held["mcp"] = create_mcp_app(api)
    api.router.routes.append(
        Route("/mcp", held["mcp"], methods=["POST", "DELETE"], include_in_schema=False)
    )

    async with live(api), _client(api, token) as client:
        tools = {tool.name: tool for tool in await client.list_tools()}

    start = tools["start_osv_scan_dependencies"]
    assert start.description == "Scans the dependencies of a repository. Inputs: ecosystem."
    assert start.inputSchema["properties"]["ecosystem"]["description"] == (
        "The registry of the packages."
    )
    assert [path for path in api.openapi()["paths"] if path.startswith("/api/workflows/")] == [
        "/api/workflows/osv-scan-dependencies/start",
    ]
    assert "osv-sort-findings" not in get_tools(api).commands


async def test_a_workflow_file_waits_for_the_person_unless_they_name_it(
    manifests, druks_db, account, pat_token, monkeypatch
):
    set_endpoint("https://druks.example.com")
    (manifests / "release-druks-app.yaml").write_text(
        WORKFLOW_FILE.format(name="release-druks-app", on_demand="true").replace(
            "ecosystem", "repo"
        )
    )
    loader.load_installed_apps()
    api = FastAPI()
    api.add_exception_handler(AgentApiError, _agent_api_error_handler)
    loader.load(api)
    mcp = create_mcp_app(api)
    api.router.routes.append(
        Route("/mcp", mcp, methods=["POST", "DELETE"], include_in_schema=False)
    )
    monkeypatch.setattr("druks.api.server.app", api)
    monkeypatch.setattr(Workflow, "start", classmethod(_START_WORKFLOW))
    conversation = await Conversation.create(druks_db, account_id=account.id, body="Release it")
    message = await conversation.get_unanswered_message(druks_db)
    assert await message.mark_delivered(druks_db)
    await druks_db.commit()
    headers = {CONVERSATION_HEADER: conversation.id}
    async with mcp.lifespan(api), _client(api, pat_token, headers=headers) as client:
        refusal = await _call_error(client, "start_release_druks_app", {"repo": "acme/web"})
        assert refusal["code"] == "START_CONFIRMATION_REQUIRED"
        assert not await druks_db.scalar(select(Run))
        question = await finish_question(druks_db, conversation, message)
        assert question.question["question"] == (
            "Start **Release druks app**?\n\n"
            "Scans the dependencies of a repository.\n\n- Repo: acme/web"
        )
        command = await conversation.create_message(druks_db, "!release-druks-app acme/web")
        await chat.deliver_pending(druks_db, conversation)
    [run] = await druks_db.scalars(select(Run))
    assert command.state == MessageState.REPLIED
    note, reply = await druks_db.scalars(
        select(Message)
        .where(Message.reply_to == command.id)
        .order_by(Message.created_at, Message.id)
    )
    assert note.is_internal and note.state == MessageState.DEFERRED
    assert run.id in note.body
    assert reply.body == (
        f"Release druks app started. [Open the run](https://druks.example.com/runs/{run.id})"
    )


async def test_a_command_starts_a_workflow_on_the_row_that_a_person_names(
    manifests, druks_db, declared_services, account, monkeypatch
):
    vendors = (Path(__file__).parent / "vendor-review.yaml").read_text()
    api, mcp, table = await _load_vendors(manifests, druks_db, "vendor_names", vendors)
    row_id = await druks_db.scalar(
        insert(table).values(repo="acme/billing", stage="new").returning(table.c.id)
    )
    start = AsyncMock(return_value="1")
    monkeypatch.setattr("druks.api.server.app", api)
    monkeypatch.setattr(get_workflow("vendor_names.research_vendor"), "start", start)
    conversation = await Conversation.create(druks_db, account_id=account.id)

    async with mcp.lifespan(api):
        for name in ("acme/billing", "acme/search"):
            command = await conversation.create_message(
                druks_db, f"!vendor_names.research_vendor {name} plans"
            )
            await chat.deliver_command(druks_db, conversation, command)

    [started] = start.await_args_list
    assert started.kwargs["subject"].id == row_id
    assert started.args[0]["subject"] == "plans"
    refusal = await druks_db.scalar(select(Message).where(Message.reply_to == command.id))
    assert refusal.body == (
        "'acme/search' does not name exactly one Vendor. Check the name, or give the number at "
        "the end of the address of its page.\n\n"
        "`!vendor_names.research_vendor <vendor> <subject>`"
    )


async def test_a_schedule_start_with_no_input_names_the_earlier_run_that_has_not_finished(
    manifests, druks_db, account, monkeypatch
):
    set_endpoint("https://druks.example.com")
    monkeypatch.setattr(Workflow, "start", classmethod(_START_WORKFLOW))
    (manifests / "sweep-stale-repos.yaml").write_text(
        "apiVersion: druks/v1\nkind: Workflow\nname: sweep-stale-repos\n"
        'runs: {onDemand: true}\nsteps:\n  - {name: sweep, run: "true"}\n'
    )
    loader.load_installed_apps()
    api = FastAPI()
    api.add_exception_handler(RowRefusedError, _row_refused_handler)
    loader.load(api)
    mcp = create_mcp_app(api)
    api.router.routes.append(
        Route("/mcp", mcp, methods=["POST", "DELETE"], include_in_schema=False)
    )
    monkeypatch.setattr("druks.api.server.app", api)
    conversation = await Conversation.create(druks_db, account_id=account.id, body="Sweep daily")
    schedule = await Schedule.create(
        druks_db,
        account=account,
        agent_id=conversation.agent_id,
        conversation_id=conversation.id,
        tool="start_sweep_stale_repos",
        arguments={},
        cron="0 9 * * *",
        tool_names=["start_sweep_stale_repos"],
    )
    earlier = await seed_run(druks_db, kind="sweep-stale-repos", account_id=account.id)
    await druks_db.commit()

    async with mcp.lifespan(api):
        with pytest.raises(ScheduleSkipped) as skipped:
            await call_tool(schedule.id)

    assert str(skipped.value) == (
        "An earlier run of the workflow has not finished: "
        f"https://druks.example.com/runs/{earlier.id}. Wait for that run, or stop it. Then "
        "start the workflow again."
    )
    assert (await druks_db.scalars(select(Run.id))).all() == [earlier.id]
