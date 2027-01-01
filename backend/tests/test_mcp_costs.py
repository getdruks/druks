from datetime import UTC, datetime, timedelta

import pytest
from druks.accounts.enums import AccountKind, Role
from druks.accounts.models import Account
from druks.chat.enums import ConversationSource
from druks.chat.models import Conversation
from druks.secrets.datastructures import Audience
from druks.secrets.enums import SecretKind
from druks.secrets.models import VaultSecret
from druks.testing import seed_call, seed_run
from druks_field_notes.workflows import Summarize


@pytest.fixture
async def mcp_conversation(druks_db):
    await Account.get_or_create(druks_db, "op@example.com")
    owner = await Account.create_for_bot(druks_db, AccountKind.BOT)
    connection = await VaultSecret.store(
        druks_db,
        SecretKind.SESSION,
        Audience.service("mcp"),
        account_id=owner.id,
        identity={"app": "field_notes"},
        secrets={},
    )
    return await Conversation.get_or_create_for_user(
        druks_db,
        connection,
        owner.id,
        source=ConversationSource.MCP,
        user_id="person-123",
        user_name="",
        user_phone="",
        thread_id="",
    )


@pytest.fixture
async def mcp_run(druks_db, mcp_conversation):
    run = await seed_run(druks_db, kind=Summarize.kind, account_id=mcp_conversation.account_id)
    run.conversation_id = mcp_conversation.id
    await druks_db.flush()
    return run


async def test_costs_totals_each_person_and_app(druks_db, druks_client, mcp_conversation, mcp_run):
    for cost in (0.1, 0.2):
        call = await seed_call(druks_db, mcp_run, "summarize")
        call.cost_usd = cost
        call.finished_at = datetime.now(UTC) - timedelta(days=400)
    await mcp_conversation.connection.revoke("user")

    for app, people in (
        ("field_notes", (("person-123", 0.94), ("person-456", 2.0))),
        ("software_factory", (("person-123", 3.0),)),
    ):
        owner = await Account.create_for_bot(druks_db, AccountKind.BOT)
        connection = await VaultSecret.store(
            druks_db,
            SecretKind.SESSION,
            Audience.service("mcp"),
            account_id=owner.id,
            identity={"app": app},
            secrets={},
        )

        for user_id, cost in people:
            conversation = await Conversation.get_or_create_for_user(
                druks_db,
                connection,
                owner.id,
                source=ConversationSource.MCP,
                user_id=user_id,
                user_name="",
                user_phone="",
                thread_id="",
            )
            run = await seed_run(druks_db, kind=Summarize.kind, account_id=owner.id)
            run.conversation_id = conversation.id
            call = await seed_call(druks_db, run, "summarize", status="running")
            call.cost_usd = cost
    await druks_db.flush()

    response = await druks_client.get("/api/apps/chat/services/mcp/costs")

    assert response.status_code == 200
    assert response.json() == [
        {"app": "field_notes", "userId": "person-123", "costUsd": "1.2400"},
        {"app": "field_notes", "userId": "person-456", "costUsd": "2.0000"},
        {"app": "software_factory", "userId": "person-123", "costUsd": "3.0000"},
    ]


async def test_costs_increase_after_another_call(druks_db, druks_client, mcp_run):
    call = await seed_call(druks_db, mcp_run, "summarize")
    call.cost_usd = 1.24
    await druks_db.flush()
    before = await druks_client.get("/api/apps/chat/services/mcp/costs")
    assert before.status_code == 200
    assert before.json() == [{"app": "field_notes", "userId": "person-123", "costUsd": "1.2400"}]

    call = await seed_call(druks_db, mcp_run, "summarize")
    call.cost_usd = 0.5
    await druks_db.flush()

    after = await druks_client.get("/api/apps/chat/services/mcp/costs")
    again = await druks_client.get("/api/apps/chat/services/mcp/costs")

    assert after.status_code == again.status_code == 200
    assert (
        after.json()
        == again.json()
        == [{"app": "field_notes", "userId": "person-123", "costUsd": "1.7400"}]
    )


@pytest.mark.parametrize(
    ("costs", "total"),
    [((), "0.0000"), ((None,), "0.0000"), ((1.24, None), "1.2400")],
)
async def test_costs_counts_missing_costs_as_zero(druks_db, druks_client, mcp_run, costs, total):
    for cost in costs:
        call = await seed_call(druks_db, mcp_run, "summarize")
        call.cost_usd = cost
    await druks_db.flush()

    response = await druks_client.get("/api/apps/chat/services/mcp/costs")

    assert response.status_code == 200
    assert response.json() == [{"app": "field_notes", "userId": "person-123", "costUsd": total}]


async def test_costs_excludes_phone_conversations(
    druks_db, druks_client, mcp_conversation, mcp_run
):
    mcp_conversation.source = ConversationSource.CALL
    mcp_conversation.connection.audience = Audience.service("twilio")
    call = await seed_call(druks_db, mcp_run, "summarize")
    call.cost_usd = 5.0
    await druks_db.flush()

    response = await druks_client.get("/api/apps/chat/services/mcp/costs")

    assert response.status_code == 200
    assert response.json() == []


async def test_costs_omits_people_without_runs(druks_client, mcp_conversation):
    response = await druks_client.get("/api/apps/chat/services/mcp/costs")

    assert response.status_code == 200
    assert response.json() == []


async def test_member_cannot_read_costs(druks_db, druks_client):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    admin.role = Role.ADMIN
    member = await Account.get_or_create(druks_db, "op@example.com")
    member.role = Role.MEMBER
    await druks_db.flush()

    response = await druks_client.get("/api/apps/chat/services/mcp/costs")

    assert response.status_code == 403
