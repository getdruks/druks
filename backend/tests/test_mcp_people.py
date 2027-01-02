import json
from contextlib import asynccontextmanager
from dataclasses import asdict
from typing import Annotated
from urllib.parse import parse_qs

import httpx2
import pytest
from conftest import ConfigOutput, InTestModule, connect_anthropic_subscription
from druks import registry
from druks.accounts.models import Account, PersonalAccessToken
from druks.agents.models import Agent
from druks.api.dependencies import commit_before_response
from druks.apps import App
from druks.catalog import Catalog
from druks.chat import Bot, BotUser, service
from druks.chat.channels.mcp.services import Mcp
from druks.chat.constants import CONVERSATION_HEADER
from druks.chat.dependencies import current_conversation
from druks.chat.enums import ConversationSource
from druks.chat.models import Conversation
from druks.durable.dbos_state import workflow_status
from druks.durable.enums import TERMINAL_STATES
from druks.durable.models import Run
from druks.harnesses.exceptions import AgentConfigError
from druks.mcp import server
from druks.mcp.constants import RUN_FAILED_MESSAGE
from druks.secrets.datastructures import Audience
from druks.secrets.enums import SecretKind
from druks.secrets.models import VaultSecret
from druks.testing import configure_app_for_test, make_settings, seed_call
from druks.user_settings.models import InstallationSettings, SettingsOverride
from druks.workflows import Instruction, Workflow
from druks_field_notes.app import FieldNotes
from druks_field_notes.routes import router as notes_router
from fastapi import APIRouter, Body, Depends, FastAPI, Request
from fastmcp.client import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.server.auth import AccessToken
from sqlalchemy import select, update
from starlette.routing import Route

BASE_URL = "https://druks.example.com"
SIGN_IN_URL = "https://sign-in.example.com"
IDENTITY_HEADER = "X-Edge-Email"
PEOPLE = {
    "person-a-token": {"id": "person-a", "name": "First person"},
    "person-b-token": {"id": "person-b", "name": "Second person"},
}
START_WORKFLOW = Workflow.start.__func__


class People(InTestModule, App):
    name = "mcp_people"
    package = __name__
    bot = Bot(prompt="unused.md", user_tools=("start_work",), admin_tools=("admin_tool",))
    review = Instruction(prompt="review.md", contract=ConfigOutput)


class Work(Workflow):
    async def run(self) -> None:
        await People.review()


@pytest.fixture
def sign_in_service(monkeypatch):
    service = {"status": 200, "is_down": False, "requests": [], "person": None}
    original_client = httpx2.AsyncClient

    def respond(request):
        service["requests"].append(request)
        assert request.method == "POST"
        assert str(request.url) == f"{SIGN_IN_URL}/identity"
        assert request.headers["authorization"] == "Bearer installation-secret"
        if service["is_down"]:
            raise httpx2.ConnectError("No answer.", request=request)
        token = parse_qs(request.content.decode())["token"][0]
        return httpx2.Response(service["status"], json=service["person"] or PEOPLE[token])

    def client(**kwargs):
        kwargs.setdefault("transport", httpx2.MockTransport(respond))
        return original_client(**kwargs)

    monkeypatch.setattr(httpx2, "AsyncClient", client)
    return service


@pytest.fixture
async def app(tmp_path, druks_db, monkeypatch, sign_in_service):
    configure_app_for_test(
        settings=make_settings(
            tmp_path,
            identity={"mode": "header", "header": IDENTITY_HEADER},
            manager={
                "name": "Sign-in service",
                "jwks_url": f"{SIGN_IN_URL}/jwks",
                "issuer": SIGN_IN_URL,
                "audience": "installation",
                "services": ["mcp"],
                "token": "installation-secret",
                "authorization_endpoint": f"{SIGN_IN_URL}/authorize",
                "token_endpoint": f"{SIGN_IN_URL}/token",
                "identity_endpoint": f"{SIGN_IN_URL}/identity",
            },
            urls={"webhook_host": "druks.example.com"},
        ),
        authenticated=False,
    )
    monkeypatch.setattr(registry, "iter_apps", lambda: [People, FieldNotes])
    monkeypatch.setattr(server, "iter_apps", lambda: [People, FieldNotes])
    monkeypatch.setattr(Workflow, "start", classmethod(START_WORKFLOW))
    verify_pat = server.PatTokenVerifier.verify_token

    async def verify_token(self, token):
        if token in PEOPLE:
            return AccessToken(
                token=token,
                client_id=PEOPLE[token]["id"],
                scopes=[],
                claims={"person": PEOPLE[token], "allowed_tools": []},
            )
        return await verify_pat(self, token)

    monkeypatch.setattr(server.PatTokenVerifier, "verify_token", verify_token)

    @asynccontextmanager
    async def lifespan(api):
        async with mcp.lifespan(api):
            yield

    api = FastAPI(
        lifespan=lifespan,
        dependencies=[
            Depends(commit_before_response, scope="function"),
            Depends(current_conversation),
        ],
    )
    router = APIRouter()

    @router.post("/work", tags=["bot"], operation_id="start_work")
    async def start_work(
        body: Annotated[str, Body(embed=True)], user: BotUser, request: Request
    ) -> dict:
        """Start work for the person who calls."""
        return {
            "run": await Work.start(subject=None),
            "user": asdict(user),
            "body": body,
            "identity": request.headers.get(IDENTITY_HEADER),
        }

    @router.post("/admin", tags=["bot"], operation_id="admin_tool")
    async def admin_tool(body: Annotated[str, Body(embed=True)]) -> dict:
        """Start work for the admin."""
        return {"run": await Work.start(subject=None)}

    @router.post("/operator", tags=["agent"], operation_id="operator_tool")
    async def operator_tool(body: Annotated[str, Body(embed=True)]) -> dict:
        """Start work for the operator."""
        return {"run": await Work.start(subject=None)}

    api.include_router(router, prefix="/api/apps/mcp_people", tags=[People.name])
    api.include_router(notes_router, prefix="/api/apps/field_notes", tags=[FieldNotes.name])
    for tag in ("browser", "rig"):
        api.add_api_route(
            f"/{tag}", operator_tool, methods=["POST"], operation_id=f"{tag}_tool", tags=[tag]
        )
    mcp = server.create_mcp_app(api)
    # The catalog describes the tools of the API that serves them.
    monkeypatch.setattr("druks.api.server.app", api)
    api.router.routes.append(Route("/mcp", mcp, methods=["POST", "DELETE"]))
    await Account.get_or_create(druks_db, "operator@example.com")
    settings = await InstallationSettings.get_or_create(druks_db)
    await settings.update(default_model="anthropic/claude-sonnet-4-6", default_billing="api_key")
    await VaultSecret.store(
        druks_db, SecretKind.STATIC, Audience.provider("anthropic"), secrets={"value": "test-key"}
    )
    return api


def agent_client(app, token="person-a-token", *, headers=None) -> Client:
    def http_client(**kwargs):
        kwargs.pop("verify", None)
        return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), **kwargs)

    return Client(
        StreamableHttpTransport(
            f"{BASE_URL}/mcp", auth=token, headers=headers, httpx_client_factory=http_client
        )
    )


async def test_people_list_only_live_connections_without_an_identity_request(
    app, druks_db, sign_in_service
):
    connection = await Mcp.link(druks_db, People)
    notes_connection = await Mcp.link(druks_db, FieldNotes)
    sign_in_service["is_down"] = True

    async with app.router.lifespan_context(app), agent_client(app) as client:
        tools = {tool.name: tool for tool in await client.list_tools()}
        assert set(tools) == {"mcp_people_start_work", "field_notes_jot_note", "get_run"}
        terminal_states = ", ".join(terminal.value for terminal in TERMINAL_STATES[:-1])
        assert (
            f"Stop at {terminal_states}, or {TERMINAL_STATES[-1].value}."
            in tools["get_run"].description
        )
        operator = await Account.get_or_create(druks_db, "operator@example.com")

        for allowed_tools in (None, ["get_run"]):
            _, token = await PersonalAccessToken.create(
                druks_db, account_id=operator.id, name="operator", allowed_tools=allowed_tools
            )
            async with agent_client(app, token) as operator_client:
                assert "get_run" not in {tool.name for tool in await operator_client.list_tools()}

        await connection.revoke("user")
        assert {tool.name for tool in await client.list_tools()} == {
            "field_notes_jot_note",
            "get_run",
        }
        refused = await client.call_tool(
            "mcp_people_start_work", {"body": "work"}, raise_on_error=False
        )
        await notes_connection.revoke("user")
        assert not await client.list_tools()

    assert refused.is_error
    assert sign_in_service["requests"] == []
    assert not list(await druks_db.scalars(select(Run)))


async def test_a_list_of_tools_reads_the_catalog_once(app, druks_db, monkeypatch):
    for owner in (People, FieldNotes):
        await Mcp.link(druks_db, owner)
    operator = await Account.get_or_create(druks_db, "operator@example.com")
    _, token = await PersonalAccessToken.create(
        druks_db, account_id=operator.id, name="operator", allowed_tools=None
    )
    read_catalog = Catalog.current.__func__
    reads = []

    async def count_read(cls, session):
        reads.append(session)
        return await read_catalog(cls, session)

    monkeypatch.setattr(Catalog, "current", classmethod(count_read))
    async with (
        app.router.lifespan_context(app),
        agent_client(app) as person,
        agent_client(app, token) as agent,
    ):
        for client in (person, agent):
            reads.clear()
            assert await client.list_tools()
            assert len(reads) == 1


async def test_person_cannot_call_operator_or_admin_tools(app, druks_db, sign_in_service):
    await Mcp.link(druks_db, People)

    async with app.router.lifespan_context(app), agent_client(app) as client:
        allowed = await client.call_tool("mcp_people_start_work", {"body": "work"})
        for name in (
            "mcp_people_operator_tool",
            "mcp_people_admin_tool",
            "browser_tool",
            "rig_tool",
        ):
            refused = await client.call_tool(name, {"body": "work"}, raise_on_error=False)
            assert refused.is_error

    assert list(await druks_db.scalars(select(Run.id))) == [allowed.structured_content["run"]]
    assert len(sign_in_service["requests"]) == 1


async def test_person_calls_as_the_connection_bot_and_reports_to_the_conversation(app, druks_db):
    connection = await Mcp.link(druks_db, People)

    async with app.router.lifespan_context(app), agent_client(app) as client:
        result = await client.call_tool("mcp_people_start_work", {"body": "work"})

    assert result.structured_content["user"] == {
        **PEOPLE["person-a-token"],
        "phone": "",
        "source": "mcp",
    }
    run = await druks_db.get(Run, result.structured_content["run"])
    conversation = await druks_db.get(Conversation, run.conversation_id)
    assert run.account_id == conversation.account_id == connection.account_id
    assert conversation.connection_id == connection.id
    assert not await service.report_run(druks_db, run, "Work ended.", outcome="ended")
    [message] = await conversation.list_pending_messages(druks_db)
    assert message.body == "Work ended."


async def test_people_have_separate_conversations_and_reuse_their_own(
    app, druks_db, sign_in_service
):
    await Mcp.link(druks_db, People)
    conversations = []

    async with app.router.lifespan_context(app):
        for token in ("person-a-token", "person-b-token", "person-a-token"):
            async with agent_client(app, token) as client:
                result = await client.call_tool("mcp_people_start_work", {"body": "work"})
                run = await druks_db.get(Run, result.structured_content["run"])
                conversations.append(run.conversation_id)

    assert conversations[0] == conversations[2]
    assert conversations[0] != conversations[1]
    assert [
        parse_qs(request.content.decode())["token"][0] for request in sign_in_service["requests"]
    ] == ["person-a-token", "person-b-token", "person-a-token"]


async def test_person_headers_cannot_select_another_person(app, druks_db):
    await Mcp.link(druks_db, People)

    async with app.router.lifespan_context(app):
        async with agent_client(app, "person-b-token") as client:
            result = await client.call_tool("mcp_people_start_work", {"body": "work"})
        other_run = await druks_db.get(Run, result.structured_content["run"])
        headers = {
            CONVERSATION_HEADER: other_run.conversation_id,
            IDENTITY_HEADER: "operator@example.com",
        }
        async with agent_client(app, headers=headers) as client:
            result = await client.call_tool("mcp_people_start_work", {"body": "work"})

    run = await druks_db.get(Run, result.structured_content["run"])
    conversation = await druks_db.get(Conversation, run.conversation_id)
    assert result.structured_content["user"]["id"] == conversation.user_id == "person-a"
    assert run.conversation_id != other_run.conversation_id
    assert not result.structured_content["identity"]


@pytest.mark.parametrize("is_saved_agent", [False, True])
async def test_mcp_run_never_uses_a_subscription(app, druks_db, is_saved_agent):
    connection = await Mcp.link(druks_db, People)
    operator = await Account.get_or_create(druks_db, "operator@example.com")
    await connect_anthropic_subscription(operator.username)
    agent_id = None
    if is_saved_agent:
        agent = await Agent.create(
            druks_db,
            owner=operator,
            name="Reviewer",
            description="Reviews work",
            instructions="Review the work.",
            skills=[],
            services=[],
            harness="claude",
            model="anthropic/claude-sonnet-4-6",
            is_private=True,
        )
        agent_id = agent.id
    else:
        await SettingsOverride.set_agent_billing(druks_db, People.review.id, "subscription")
    await connection.revoke("user")

    with pytest.raises(AgentConfigError, match="Anthropic"):
        await People.review._get_config(
            druks_db, account_id=connection.account_id, agent_id=agent_id
        )


@pytest.mark.parametrize(
    ("status", "person"), [(403, None), (None, None), (200, PEOPLE["person-b-token"])]
)
async def test_identity_refusal_starts_no_run_and_leaves_the_tool_list(
    app, druks_db, sign_in_service, status, person
):
    await Mcp.link(druks_db, People)
    sign_in_service.update(status=status, is_down=not status, person=person)

    async with app.router.lifespan_context(app), agent_client(app) as client:
        refused = await client.call_tool(
            "mcp_people_start_work", {"body": "work"}, raise_on_error=False
        )
        assert {tool.name for tool in await client.list_tools()} == {
            "mcp_people_start_work",
            "get_run",
        }

    assert refused.is_error
    assert "The sign-in service refused the call." in refused.content[0].text
    assert SIGN_IN_URL in refused.content[0].text
    assert len(sign_in_service["requests"]) == 1
    assert not list(await druks_db.scalars(select(Run)))
    assert not list(await druks_db.scalars(select(Conversation)))


async def test_person_reads_run_state_and_result_after_identity_refusal(
    app, druks_db, sign_in_service
):
    await Mcp.link(druks_db, People)
    result = {"url": "https://result.example.com"}

    async with app.router.lifespan_context(app), agent_client(app) as client:
        started = await client.call_tool("mcp_people_start_work", {"body": "work"})
        run = await druks_db.get(Run, started.structured_content["run"])
        sign_in_service["status"] = 403
        sign_in_service["requests"].clear()
        pending = await client.call_tool("get_run", {"run_id": run.id})
        assert pending.structured_content == {
            "state": "scheduled",
            "result": None,
            "failure": None,
        }

        run.result = result
        await service.report_result(druks_db, run, result=result)
        conversation = await druks_db.get(Conversation, run.conversation_id)
        [report] = await conversation.list_pending_messages(druks_db)
        await druks_db.execute(
            update(workflow_status)
            .where(workflow_status.c.workflow_uuid == run.id)
            .values(status="SUCCESS")
        )
        finished = await client.call_tool("get_run", {"run_id": run.id})

    assert finished.structured_content == {
        "state": "finished",
        "result": report.body,
        "failure": None,
    }
    assert sign_in_service["requests"] == []


@pytest.mark.parametrize(
    ("status", "state", "reason", "failure"),
    [
        ("ERROR", "failed", None, RUN_FAILED_MESSAGE),
        ("CANCELLED", "cancelled", "The operator stopped work.", "The operator stopped work."),
    ],
)
async def test_get_run_gives_the_cancel_reason_and_no_error_details(
    app, druks_db, status, state, reason, failure
):
    await Mcp.link(druks_db, People)

    async with app.router.lifespan_context(app), agent_client(app) as client:
        started = await client.call_tool("mcp_people_start_work", {"body": "work"})
        run = await druks_db.get(Run, started.structured_content["run"])
        await seed_call(
            druks_db,
            run,
            People.review.id,
            status="failed",
            last_error=f"{People.review.id}: HarnessInvalidOutputError: See /data/stdout.jsonl",
        )
        run.failure = reason
        await druks_db.flush()
        await druks_db.execute(
            update(workflow_status)
            .where(workflow_status.c.workflow_uuid == run.id)
            .values(status=status)
        )
        result = await client.call_tool("get_run", {"run_id": run.id})

    assert result.structured_content == {"state": state, "result": None, "failure": failure}


async def test_get_run_hides_runs_outside_the_persons_conversations(app, druks_db):
    await Mcp.link(druks_db, People)
    operator = await Account.get_or_create(druks_db, "operator@example.com")
    _, operator_token = await PersonalAccessToken.create(
        druks_db, account_id=operator.id, name="operator"
    )

    async with app.router.lifespan_context(app):
        async with agent_client(app, "person-b-token") as client:
            other = await client.call_tool("mcp_people_start_work", {"body": "work"})
        async with agent_client(app, operator_token) as client:
            operator_run = await client.call_tool("mcp_people_operator_tool", {"body": "work"})
        conversation = Conversation(
            account_id=operator.id,
            source=ConversationSource.WEB,
            user_id=PEOPLE["person-a-token"]["id"],
        )
        druks_db.add(conversation)
        await druks_db.flush()
        run = await druks_db.get(Run, operator_run.structured_content["run"])
        run.conversation_id = conversation.id
        await druks_db.flush()
        async with agent_client(app) as client:
            for run_id in (
                other.structured_content["run"],
                operator_run.structured_content["run"],
                "missing-run",
            ):
                refused = await client.call_tool(
                    "get_run", {"run_id": run_id}, raise_on_error=False
                )
                assert refused.is_error
                assert json.loads(refused.content[0].text) == {
                    "code": "RUN_NOT_FOUND",
                    "message": f"No run {run_id}.",
                    "retryable": False,
                }
