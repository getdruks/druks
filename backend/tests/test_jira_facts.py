import base64
from types import SimpleNamespace

import httpx
import pytest
from conftest import connect_service
from druks.accounts.models import Account
from druks.mcp import models as mcp_models
from druks.sandbox.datastructures import McpServer
from druks.services.models import ServiceFacts
from druks.services.sign_ins import list_service_facts

ATLASSIAN = McpServer(name="atlassian", url="https://mcp.atlassian.com/v2/mcp")
CARD_LOGIN = "Basic " + base64.b64encode(b"svc@example.com:jira-token").decode()


def _issue_type(*statuses: str) -> dict:
    return {"name": "Task", "statuses": [{"name": status} for status in statuses]}


def fake_jira(monkeypatch) -> SimpleNamespace:
    """Answer each request to Jira's site and gateway with the projects in ``projects`` and
    the issue types of each project in ``statuses``. ``calls`` holds the Authorization of
    each request. With ``has_more``, the site has more projects than one page holds. Like
    Jira, it lists a project in ``administered`` only to a search for the projects that
    the account can view, and refuses a read of its statuses with HTTP 404."""
    jira = SimpleNamespace(
        calls=[],
        has_more=False,
        projects=[{"key": "ENG", "name": "Engineering"}, {"key": "OPS", "name": "Ops"}],
        administered=[{"key": "SEC", "name": "Security"}],
        statuses={
            "ENG": [_issue_type("To Do", "In Progress", "Done"), _issue_type("To Do", "Done")],
            "OPS": [_issue_type("Open")],
        },
    )

    async def handle(transport, request):
        jira.calls.append(request.headers["Authorization"])
        path = request.url.path
        if path == "/_edge/tenant_info":
            return httpx.Response(200, request=request, json={"cloudId": "cloud-1"})
        if path == "/ex/jira/cloud-1/rest/api/3/project/search":
            projects = jira.projects
            if request.url.params.get("action", "view") == "view":
                projects = projects + jira.administered
            page = {"isLast": not jira.has_more, "values": projects}
            return httpx.Response(200, request=request, json=page)
        key = path.removeprefix("/ex/jira/cloud-1/rest/api/3/project/").removesuffix("/statuses")
        if key in jira.statuses:
            return httpx.Response(200, request=request, json=jira.statuses[key])
        return httpx.Response(404, request=request, json={"errorMessages": ["No project"]})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)
    return jira


@pytest.fixture
async def jira_card(druks_db):
    # The first account is the default one, which reaches Atlassian's MCP server with the
    # card's login.
    await Account.get_or_create(druks_db, "op@example.com")
    await mcp_models.McpServer.create(druks_db, name="atlassian", url=ATLASSIAN.url, is_oauth=True)
    return await connect_service(
        "jira",
        identity={"email": "svc@example.com", "base_url": "https://acme.atlassian.net"},
        secrets={"api_key": "jira-token", "webhook_secret": "hook"},
    )


async def test_a_box_that_reaches_jira_is_told_each_project_that_it_browses_with_its_statuses(
    druks_db, jira_card, monkeypatch
):
    jira = fake_jira(monkeypatch)
    default_account = await Account.get_default(druks_db)

    [entry] = await list_service_facts(druks_db, default_account.id, [], [ATLASSIAN])

    assert entry["facts"] == {
        "ENG (Engineering) statuses": ["To Do", "In Progress", "Done"],
        "OPS (Ops) statuses": ["Open"],
    }
    assert set(jira.calls) == {CARD_LOGIN}


async def test_a_site_with_more_projects_than_one_read_holds_is_told_nothing(
    druks_db, jira_card, monkeypatch
):
    fake_jira(monkeypatch).has_more = True
    default_account = await Account.get_default(druks_db)

    assert await list_service_facts(druks_db, default_account.id, [], [ATLASSIAN]) == []
    assert not await druks_db.get(ServiceFacts, jira_card.id)
