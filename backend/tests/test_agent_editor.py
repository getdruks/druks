from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from conftest import IDENTITY_HEADER, connect_anthropic_subscription, header_client
from druks.accounts.models import Account
from druks.chat.models import Conversation
from druks.schedules.models import Schedule
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.services.exceptions import ServiceNotConnectedError

AGENT = {
    "name": "Reviewer",
    "description": "Reviews changes",
    "instructions": "Read the diff.",
    "skills": [],
    "harness": "claude",
    "model": "anthropic/claude-opus-4-7",
    "isPrivate": False,
}


async def test_create_accepts_a_picture_and_an_admin_channel(tmp_path: Path, druks_db, monkeypatch):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    member = await Account.get_or_create(druks_db, "member@example.com")
    headers = {IDENTITY_HEADER: admin.username}
    monkeypatch.setattr(
        "druks.chat.channels.slack.channel.SlackChannel.list_rooms",
        AsyncMock(return_value=[{"id": "C1", "name": "security"}]),
    )
    with header_client(tmp_path) as client:
        picture = client.post(
            "/api/core/uploads", files={"file": ("face.png", b"png")}, headers=headers
        ).json()
        created = client.post(
            "/api/agents",
            json={**AGENT, "picture": picture["id"], "channelId": "C1"},
            headers=headers,
        )
        channels = client.get("/api/agents/channels", headers=headers)
        forbidden = client.post(
            "/api/agents",
            json={**AGENT, "name": "Other", "channelId": "C1"},
            headers={IDENTITY_HEADER: member.username},
        )
        stolen_picture = client.post(
            "/api/agents",
            json={**AGENT, "name": "Other", "picture": picture["id"]},
            headers={IDENTITY_HEADER: member.username},
        )

    assert created.status_code == 201
    assert created.json()["picture"]["id"] == picture["id"]
    assert created.json()["channelId"] == "C1"
    assert channels.json() == [
        {"id": "C1", "name": "security", "agentId": created.json()["id"], "agentName": "Reviewer"}
    ]
    assert forbidden.status_code == 403
    assert stolen_picture.status_code == 422


@pytest.mark.parametrize("editor", ["owner", "admin"])
async def test_private_save_stops_other_accounts_schedules_and_clears_the_channel(
    tmp_path: Path, druks_db, monkeypatch, editor: str
):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    other = await Account.get_or_create(druks_db, "ana@example.com")
    stopped = AsyncMock()
    monkeypatch.setattr("druks.schedules.models.DBOS.delete_schedule_async", stopped)
    monkeypatch.setattr(
        "druks.chat.channels.slack.channel.SlackChannel.list_rooms",
        AsyncMock(return_value=[{"id": "C1", "name": "security"}]),
    )
    with header_client(tmp_path) as client:
        saved = client.post(
            "/api/agents", json=AGENT, headers={IDENTITY_HEADER: owner.username}
        ).json()
        url = f"/api/agents/{saved['id']}"
        update = {**AGENT, "ownerId": owner.id, "channelId": "C1", "picture": None}
        assert (
            client.put(url, json=update, headers={IDENTITY_HEADER: admin.username}).status_code
            == 200
        )
        schedules = []
        for account in (owner, other):
            conversation = await Conversation.create(
                druks_db, account_id=account.id, body="Review payments", agent_id=saved["id"]
            )
            conversation.title = f"Review for {account.username}"
            schedules.append(
                await Schedule.create(
                    druks_db,
                    account=account,
                    conversation_id=conversation.id,
                    tool="review_payments",
                    arguments={},
                    cron="0 9 * * *",
                    tool_names=["review_payments"],
                )
            )
        await druks_db.flush()
        headers = {IDENTITY_HEADER: owner.username if editor == "owner" else admin.username}
        usage = client.get(f"{url}/usage", headers=headers)
        forbidden = client.get(f"{url}/usage", headers={IDENTITY_HEADER: other.username})
        result = client.put(url, json={**update, "isPrivate": True}, headers=headers)
        remaining = client.get(f"{url}/usage", headers=headers)

    assert usage.status_code == 200
    assert usage.json()["channelName"] == "security"
    assert {row["account"]["username"] for row in usage.json()["conversations"]} == {
        owner.username,
        other.username,
    }
    assert all(set(row) == {"account"} for row in usage.json()["conversations"])
    assert {row["id"] for row in usage.json()["schedules"]} == {
        schedule.id for schedule in schedules
    }
    assert forbidden.status_code == 403
    assert result.status_code == 200
    assert not result.json()["channelId"]
    stopped.assert_awaited_once_with(schedules[1].schedule_name)
    assert [row["id"] for row in remaining.json()["schedules"]] == [schedules[0].id]
    assert remaining.json()["conversations"] == usage.json()["conversations"]


async def test_billing_read_matches_execution_for_owner_shared_key_and_unattended_plan(
    tmp_path: Path, druks_db
):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    await connect_anthropic_subscription(admin.username)
    await connect_anthropic_subscription(owner.username)
    query = {
        "harness": AGENT["harness"],
        "model": AGENT["model"],
        "ownerId": owner.id,
    }
    headers = {IDENTITY_HEADER: admin.username}
    with header_client(tmp_path) as client:
        private = client.get(
            "/api/agents/billing", params={**query, "isPrivate": True}, headers=headers
        )
        public = client.get(
            "/api/agents/billing", params={**query, "isPrivate": False}, headers=headers
        )
        await VaultSecret.paste(
            druks_db, Audience.provider("anthropic"), "test-key", pasted_by=admin
        )
        shared = client.get(
            "/api/agents/billing", params={**query, "isPrivate": False}, headers=headers
        )

    assert private.json() == {
        "method": "subscription",
        "providerLabel": "Anthropic",
        "account": {
            "id": owner.id,
            "username": owner.username,
            "isDefault": owner.is_default,
            "role": owner.role,
        },
    }
    assert public.json()["account"]["id"] == admin.id
    assert shared.json() == {"method": "api_key", "providerLabel": "Anthropic", "account": None}


async def test_billing_read_explains_missing_credentials_and_private_key_only_harness(
    tmp_path: Path, druks_db
):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    query = {"harness": "claude", "model": AGENT["model"], "ownerId": owner.id, "isPrivate": True}
    with header_client(tmp_path) as client:
        headers = {IDENTITY_HEADER: admin.username}
        missing = client.get("/api/agents/billing", params=query, headers=headers)
        key_only = client.get(
            "/api/agents/billing", params={**query, "harness": "opencode"}, headers=headers
        )
        forbidden = client.get(
            "/api/agents/billing",
            params={**query, "ownerId": admin.id},
            headers={IDENTITY_HEADER: owner.username},
        )

    assert missing.status_code == 422
    assert "subscription" in missing.json()["detail"]
    assert key_only.status_code == 422
    assert "API key only" in key_only.json()["detail"]
    assert forbidden.status_code == 403


@pytest.mark.parametrize("error", [ServiceNotConnectedError("slack"), RuntimeError("Slack failed")])
async def test_usage_keeps_the_channel_id_when_slack_cannot_supply_its_name(
    tmp_path: Path, druks_db, monkeypatch, error: Exception
):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    headers = {IDENTITY_HEADER: admin.username}
    channels = AsyncMock(return_value=[{"id": "C1", "name": "security"}])
    monkeypatch.setattr("druks.chat.channels.slack.channel.SlackChannel.list_rooms", channels)
    with header_client(tmp_path) as client:
        agent = client.post(
            "/api/agents", json={**AGENT, "channelId": "C1"}, headers=headers
        ).json()
        channels.side_effect = error
        usage = client.get(f"/api/agents/{agent['id']}/usage", headers=headers)

    assert usage.status_code == 200
    assert usage.json()["channelName"] == "C1"


async def test_channel_choices_are_empty_without_slack(tmp_path: Path, druks_db, monkeypatch):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    monkeypatch.setattr(
        "druks.chat.channels.slack.channel.SlackChannel.list_rooms",
        AsyncMock(side_effect=ServiceNotConnectedError("slack")),
    )
    with header_client(tmp_path) as client:
        channels = client.get("/api/agents/channels", headers={IDENTITY_HEADER: admin.username})

    assert channels.status_code == 200
    assert channels.json() == []
