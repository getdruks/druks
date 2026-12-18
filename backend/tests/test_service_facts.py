from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from conftest import LINEAR_STATES, connect_service, fake_linear, install_service
from druks.accounts.models import Account
from druks.mcp import models as mcp_models
from druks.models import Base
from druks.prompts.resolver import render_prompt
from druks.registry import service_registry
from druks.sandbox.datastructures import McpServer
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.services import Connection, Service
from druks.services.constants import SERVICE_FACTS_TTL
from druks.services.github import Github
from druks.services.jira import Jira
from druks.services.linear import Linear
from druks.services.models import ServiceFacts
from druks.services.sign_ins import list_service_facts
from druks.settings import configure_settings
from druks.testing import make_settings

TRACKER = McpServer(name="linear", url="https://mcp.linear.app/mcp")
GITHUB_MCP = McpServer(name="github", url="https://api.githubcopilot.com/mcp/")
FACTS = {
    "workspace": "Acme",
    "DRU (Druks) states": ["Todo", "In Progress", "Done"],
    "OPS (Ops) states": ["Triage"],
}
LINES = [
    "workspace: Acme",
    "DRU (Druks) states: Todo, In Progress, Done",
    "OPS (Ops) states: Triage",
]


@pytest.fixture
async def linear_card(druks_db):
    # The first account is the default one, which signs in with the card's key.
    await Account.get_or_create(druks_db, "op@example.com")
    await mcp_models.McpServer.create(druks_db, name="linear", url=TRACKER.url, is_oauth=True)
    return await connect_service(
        "linear", identity={}, secrets={"api_key": "lin", "webhook_secret": "hook"}
    )


async def _keep(session, row: VaultSecret, facts: dict, age: timedelta) -> ServiceFacts:
    kept = ServiceFacts(secret_id=row.id, facts=facts, fetched_at=Base.utc_now() - age)
    session.add(kept)
    await session.flush()
    return kept


async def _list_as_the_default_account(session, mcp_servers=(TRACKER,)) -> list[dict]:
    default_account = await Account.get_default(session)
    return await list_service_facts(session, default_account.id, [], mcp_servers)


async def test_facts_older_than_a_day_are_read_again_before_a_call(
    druks_db, linear_card, monkeypatch
):
    linear = fake_linear(monkeypatch)
    await _keep(druks_db, linear_card, {"workspace": "Old"}, SERVICE_FACTS_TTL + timedelta(1))

    [entry] = await _list_as_the_default_account(druks_db)

    assert entry["lines"] == LINES
    assert entry["at"] >= Base.utc_now() - timedelta(minutes=1)
    assert linear.calls


async def test_facts_younger_than_a_day_reach_the_call_without_a_read(
    druks_db, linear_card, monkeypatch
):
    linear = fake_linear(monkeypatch)
    kept = await _keep(druks_db, linear_card, {"workspace": "Acme"}, timedelta(hours=23))

    [entry] = await _list_as_the_default_account(druks_db)

    assert (entry["lines"], entry["at"]) == (["workspace: Acme"], kept.fetched_at)
    assert not linear.calls


async def test_a_failed_read_keeps_the_old_facts_and_their_time(druks_db, linear_card, monkeypatch):
    fake_linear(monkeypatch).is_down = True
    kept = await _keep(druks_db, linear_card, {"workspace": "Old"}, timedelta(days=3))

    [entry] = await _list_as_the_default_account(druks_db)

    assert (entry["lines"], entry["at"]) == (["workspace: Old"], kept.fetched_at)


async def test_a_box_that_signs_in_as_a_person_is_told_what_that_person_sees(
    druks_db, linear_card, monkeypatch
):
    linear = fake_linear(monkeypatch)
    person = await Account.get_or_create(druks_db, "person@example.com")
    sign_in = await VaultSecret.connect(
        druks_db,
        Audience.service("linear"),
        account_id=person.id,
        refresh_token="rt",
        scopes=[],
    )
    monkeypatch.setattr(Connection, "get_access_token", AsyncMock(return_value="at-person"))

    [entry] = await list_service_facts(druks_db, person.id, [], [TRACKER])

    assert entry["lines"] == LINES
    assert set(linear.calls) == {"Bearer at-person"}
    assert await druks_db.get(ServiceFacts, sign_in.id)
    assert not await druks_db.get(ServiceFacts, linear_card.id)


async def test_a_card_connected_again_is_read_again_at_the_next_call(
    druks_db, linear_card, monkeypatch
):
    linear = fake_linear(monkeypatch)
    await _keep(druks_db, linear_card, {"workspace": "Old"}, timedelta(hours=1))

    await Linear.connect({"api_key": "lin-2"})
    [entry] = await _list_as_the_default_account(druks_db)

    assert entry["lines"] == LINES
    assert linear.calls[-1] == "lin-2"


async def test_a_card_with_an_installed_app_is_read_as_the_app(druks_db, monkeypatch):
    await Account.get_or_create(druks_db, "op@example.com")
    await mcp_models.McpServer.create(druks_db, name="linear", url=TRACKER.url, is_oauth=True)
    await install_service(
        "linear",
        access_token="at-app",
        identity={"client_id": "lin-client"},
        secrets={"client_secret": "lin-secret", "webhook_secret": "hook"},
    )
    linear = fake_linear(monkeypatch)

    [entry] = await _list_as_the_default_account(druks_db)

    assert entry["lines"] == LINES
    assert set(linear.calls) == {"Bearer at-app"}


async def test_a_restart_that_stores_the_same_card_keeps_its_facts(druks_db, linear_card, tmp_path):
    await _keep(druks_db, linear_card, {"workspace": "Old"}, timedelta(hours=1))
    card = {"api_key": "lin", "webhook_secret": "hook"}
    configure_settings(make_settings(tmp_path, services={"linear": card}))

    await Service.sync_configuration(druks_db)

    assert await druks_db.get(ServiceFacts, linear_card.id)


async def test_another_key_from_druks_toml_drops_the_facts_of_the_card(
    druks_db, linear_card, tmp_path
):
    await _keep(druks_db, linear_card, {"workspace": "Old"}, timedelta(hours=1))
    card = {"api_key": "lin-2", "webhook_secret": "hook"}
    configure_settings(make_settings(tmp_path, services={"linear": card}))

    await Service.sync_configuration(druks_db)

    assert not await druks_db.get(ServiceFacts, linear_card.id)


async def test_saving_the_card_again_with_the_same_key_reads_its_facts_again(
    druks_db, linear_card, monkeypatch
):
    fake_linear(monkeypatch)
    await _keep(druks_db, linear_card, {"workspace": "Old"}, timedelta(hours=1))

    await Linear.connect({"api_key": "lin"})
    [entry] = await _list_as_the_default_account(druks_db)

    assert entry["lines"] == LINES


async def test_a_team_whose_states_are_on_a_later_page_is_told_all_of_them(
    druks_db, linear_card, monkeypatch
):
    linear = fake_linear(monkeypatch)
    linear.state_pages = [LINEAR_STATES[:2], LINEAR_STATES[2:]]

    [entry] = await _list_as_the_default_account(druks_db)

    assert entry["lines"] == LINES


async def test_another_webhook_secret_from_druks_toml_keeps_the_facts_of_the_card(
    druks_db, linear_card, tmp_path
):
    await _keep(druks_db, linear_card, {"workspace": "Old"}, timedelta(hours=1))
    card = {"api_key": "lin", "webhook_secret": "another-hook"}
    configure_settings(make_settings(tmp_path, services={"linear": card}))

    await Service.sync_configuration(druks_db)

    assert await druks_db.get(ServiceFacts, linear_card.id)


async def _sign_in(session, username: str, slug: str, identity: dict) -> VaultSecret:
    account = await Account.get_or_create(session, username)
    return await VaultSecret.connect(
        session,
        Audience.service(slug),
        account_id=account.id,
        refresh_token="rt",
        scopes=[],
        identity={"authority": slug, **identity},
    )


PEOPLE = "Each Druks account and its own logins at these services"
ANA_LINE = "ana@example.com: GitHub analopez, Linear Ana Lopez (ana@acme.com)"


@pytest.fixture
async def ana(druks_db, linear_card, monkeypatch) -> tuple[VaultSecret, VaultSecret]:
    """A person's sign-ins at Linear and at GitHub, in a box that reads Linear's facts."""
    fake_linear(monkeypatch)
    linear = await _sign_in(
        druks_db,
        "ana@example.com",
        "linear",
        {"subject": "lin-1", "name": "Ana Lopez", "email": "ana@acme.com"},
    )
    github = await _sign_in(
        druks_db, "ana@example.com", "github", {"subject": "1", "login": "analopez"}
    )
    return linear, github


async def test_only_an_account_signed_in_to_both_services_is_mapped(druks_db, ana):
    linear, github = ana
    await _sign_in(
        druks_db,
        "bob@example.com",
        "linear",
        {"subject": "lin-2", "name": "Bob Stone", "email": "bob@acme.com"},
    )
    # GitHub's own grant is the App's, not a sign-in row: this one stands for the own grant
    # of any service that maps people, which is no person's.
    for slug in ("linear", "github"):
        await VaultSecret.connect(
            druks_db,
            Audience.service(slug),
            account_id=None,
            refresh_token="",
            scopes=[],
            identity={"login": "druks"},
        )
    linear.updated_at = github.updated_at - timedelta(hours=1)
    await druks_db.flush()

    *_, people = await _list_as_the_default_account(druks_db, [TRACKER, GITHUB_MCP])

    assert people["title"] == PEOPLE
    assert people["lines"] == [ANA_LINE]
    assert people["at"] == github.updated_at


async def test_only_a_box_that_reaches_both_services_is_told_the_people(druks_db, ana):
    *_, people = await _list_as_the_default_account(druks_db, [TRACKER, GITHUB_MCP])
    entries = await _list_as_the_default_account(druks_db)

    assert people["title"] == PEOPLE
    assert PEOPLE not in [entry["title"] for entry in entries]


async def test_a_sign_in_at_a_service_that_maps_nobody_is_left_out_of_the_line(druks_db, ana):
    slack = await _sign_in(druks_db, "ana@example.com", "slack", {"subject": "U1", "login": "ana"})
    default_account = await Account.get_default(druks_db)

    *_, people = await list_service_facts(
        druks_db,
        default_account.id,
        [Connection(service_registry.get("slack"), slack)],
        [TRACKER, GITHUB_MCP],
    )

    assert people["lines"] == [ANA_LINE]


async def test_an_account_without_a_sign_in_at_a_third_service_that_maps_people_stays_mapped(
    druks_db, ana, monkeypatch
):
    slack = service_registry.get("slack")
    monkeypatch.setattr(slack, "is_in_people_map", True)
    card = await connect_service("slack", identity={}, secrets={"bot_token": "xoxb"})
    default_account = await Account.get_default(druks_db)

    *_, people = await list_service_facts(
        druks_db, default_account.id, [Connection(slack, card)], [TRACKER, GITHUB_MCP]
    )

    assert people["lines"] == [ANA_LINE]


async def test_each_service_keeps_a_share_of_the_block(druks_db, linear_card):
    github_card = await connect_service(
        "github",
        identity={"app_id": "1", "slug": "druks", "installations": ["acme"]},
        secrets={"private_key": "pem"},
    )
    jira_card = await connect_service(
        "jira",
        identity={"email": "svc@example.com", "base_url": "https://acme.atlassian.net"},
        secrets={"api_key": "jira-token", "webhook_secret": "hook"},
    )
    repositories = {
        "Repositories that Druks did not read": "40",
        **{f"acme/repo-{index}": "default branch main; no required checks" for index in range(60)},
    }
    # Jira reads at most 20 projects, each line about 100 characters long.
    projects = {
        f"P{index} (Project {index}) statuses": ["To Do", "In Progress", "In Review", "Done"]
        for index in range(20)
    }
    states = {f"T{index} (Team {index}) states": ["Todo", "Done"] for index in range(80)}
    await _keep(druks_db, github_card, repositories, timedelta(hours=1))
    await _keep(druks_db, jira_card, projects, timedelta(hours=1))
    await _keep(druks_db, linear_card, {"workspace": "Acme", **states}, timedelta(hours=1))
    for index in range(30):
        username = f"person-{index}@example.com"
        await _sign_in(druks_db, username, "github", {"subject": str(index), "login": f"p{index}"})
        await _sign_in(
            druks_db, username, "linear", {"subject": f"lin-{index}", "name": f"Person {index}"}
        )
    connections = [
        Connection(Github, github_card),
        Connection(Jira, jira_card),
        Connection(Linear, linear_card),
    ]

    service_facts = await list_service_facts(druks_db, None, connections, [])
    block = await render_prompt("chat/_service_facts.md", service_facts=service_facts)

    assert len(block) <= 2000
    # The entry of the GitHub card is small, and keeps all of its facts.
    assert "  - GitHub App: druks\n" in block
    # A cut entry keeps its first facts and counts the rest.
    assert "  - Repositories that Druks did not read: 40\n" in block
    assert "  - workspace: Acme\n" in block
    assert "  - P0 (Project 0) statuses: To Do, In Progress, In Review, Done\n" in block
    *entries, people = service_facts
    read = [entry for entry in entries if entry["is_read"]]
    assert [entry["title"] for entry in [*read, people]] == ["GitHub", "Jira", "Linear", PEOPLE]
    for entry in [*read, people]:
        assert len(entry["lines"]) > 4
        assert entry["lines"][-1].endswith(" more not shown")
        assert f"  - {entry['lines'][-1]}\n" in block


async def test_a_long_fact_stays_under_its_cap_and_keeps_the_next_fact(druks_db, linear_card):
    states = [f"State {index}" for index in range(500)]
    facts = {"DRU (Druks) states": states, "workspace": "Acme"}
    await _keep(druks_db, linear_card, facts, timedelta(hours=1))

    [entry] = await _list_as_the_default_account(druks_db)

    states_line, workspace_line = entry["lines"]
    assert states_line.startswith("DRU (Druks) states: State 0, State 1")
    assert len(states_line) == 400
    assert workspace_line == "workspace: Acme"


async def test_the_call_after_a_failed_read_does_not_read_again(druks_db, linear_card, monkeypatch):
    linear = fake_linear(monkeypatch)
    linear.is_down = True
    await _list_as_the_default_account(druks_db)
    calls = len(linear.calls)
    linear.is_down = False

    assert await _list_as_the_default_account(druks_db) == []
    assert len(linear.calls) == calls


async def test_a_card_connected_again_after_a_failed_read_is_read_at_the_next_call(
    druks_db, linear_card, monkeypatch
):
    linear = fake_linear(monkeypatch)
    linear.is_down = True
    await _list_as_the_default_account(druks_db)
    linear.is_down = False

    await Linear.connect({"api_key": "lin"})
    [entry] = await _list_as_the_default_account(druks_db)

    assert entry["lines"] == LINES
