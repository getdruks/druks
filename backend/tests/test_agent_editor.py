from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import sqlalchemy
from conftest import IDENTITY_HEADER, connect_anthropic_subscription, header_client
from druks.accounts.models import Account
from druks.agents.models import Agent, AgentChannel
from druks.agents.schemas import AgentDraft
from druks.chat.models import Conversation
from druks.exceptions import ValidationError
from druks.schedules.models import Schedule
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.services.exceptions import ServiceNotConnectedError
from test_manifest_apps import APP_FILE, GUEST_SHELVES, RECORDS, load_records

AGENT = {
    "name": "Reviewer",
    "description": "Reviews changes",
    "instructions": "Read the diff.",
    "skills": [],
    "services": [],
    "harness": "claude",
    "model": "anthropic/claude-opus-4-7",
    "isPrivate": False,
}


async def test_only_an_admin_can_remove_the_owner_and_change_the_agent_afterwards(
    tmp_path: Path, druks_db
):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    member = await Account.get_or_create(druks_db, "member@example.com")
    as_admin = {IDENTITY_HEADER: admin.username}
    as_member = {IDENTITY_HEADER: member.username}

    with header_client(tmp_path) as client:
        agent = client.post("/api/agents", json=AGENT, headers=as_member).json()
        url = f"/api/agents/{agent['id']}"
        no_owner = {"ownerId": None}
        assert client.patch(url, json=no_owner, headers=as_member).status_code == 403
        assert client.patch(url, json=no_owner, headers=as_admin).status_code == 200
        public = client.get(url, headers=as_member).json()
        assert public["owner"] is None
        assert public["ownerId"] is None
        update = {"ownerId": member.id}
        assert client.patch(url, json=update, headers=as_member).status_code == 403
        private = client.patch(url, json={"isPrivate": True}, headers=as_admin)
        assert private.status_code == 422
        assert "needs an owner" in private.json()["detail"]
        assert client.patch(url, json=update, headers=as_admin).json()["ownerId"] == member.id


async def test_a_save_keeps_a_field_that_another_save_changed_after_the_read(druks_db):
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    draft = AgentDraft.model_validate(AGENT)
    agent = await Agent.create(druks_db, owner=owner, **draft.model_dump())
    # Another person's rename lands after this read of the agent.
    await druks_db.execute(
        sqlalchemy.update(Agent)
        .where(Agent.id == agent.id)
        .values(name="Coordinator")
        .execution_options(synchronize_session=False)
    )
    await agent.update(druks_db, editor=owner, description="Reviews every change.")
    assert (agent.name, agent.description) == ("Coordinator", "Reviews every change.")


async def test_a_private_agent_needs_an_owner_at_creation(druks_db):
    draft = AgentDraft.model_validate({**AGENT, "isPrivate": True})
    with pytest.raises(ValidationError, match="needs an owner"):
        await Agent.create(druks_db, owner=None, **draft.model_dump())


async def test_only_a_public_preview_can_have_no_owner(tmp_path: Path, druks_db):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    member = await Account.get_or_create(druks_db, "member@example.com")
    draft = {**AGENT, "ownerId": None}
    with header_client(tmp_path) as client:
        url = "/api/agents/previews"
        refused = client.post(
            url, json={"draft": draft}, headers={IDENTITY_HEADER: member.username}
        )
        assert refused.status_code == 403
        client.headers[IDENTITY_HEADER] = admin.username
        preview = client.post(url, json={"draft": draft})
        saved = await druks_db.get(Agent, preview.json()["agentId"])
        assert saved.owner_id is None
        private = client.post(url, json={"draft": {**draft, "isPrivate": True}, "startOver": True})
        assert private.status_code == 422
        assert "needs an owner" in private.json()["detail"]


async def test_only_setting_a_parent_needs_edit_rights_on_both_agents(tmp_path: Path, druks_db):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    coworker = await Account.get_or_create(druks_db, "coworker@example.com")
    headers = {IDENTITY_HEADER: owner.username}
    with header_client(tmp_path) as client:
        parent = client.post(
            "/api/agents",
            json={**AGENT, "name": "Coordinator"},
            headers={IDENTITY_HEADER: coworker.username},
        ).json()
        agent = client.post("/api/agents", json=AGENT, headers=headers).json()
        url = f"/api/agents/{agent['id']}"
        update = {"parentId": parent["id"]}
        assert client.patch(url, json=update, headers=headers).status_code == 403
        assigned = client.patch(url, json=update, headers={IDENTITY_HEADER: admin.username})
        assert assigned.json()["parentId"] == parent["id"]
        renamed = client.patch(url, json={**update, "name": "Reviewer A"}, headers=headers)
        assert renamed.json()["parentId"] == parent["id"]
        detached = client.patch(url, json={"parentId": None}, headers=headers)
        assert detached.json()["parentId"] is None


async def test_an_agent_cannot_be_shown_under_itself_or_at_a_second_level(tmp_path: Path, druks_db):
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    with header_client(tmp_path) as client:
        client.headers[IDENTITY_HEADER] = owner.username
        parent = client.post("/api/agents", json={**AGENT, "name": "Coordinator"}).json()
        child = client.post("/api/agents", json={**AGENT, "parentId": parent["id"]}).json()
        assert child["parentId"] == parent["id"]
        other = client.post("/api/agents", json={**AGENT, "name": "Other"}).json()
        for agent, new_parent in ((other, other), (other, child), (parent, other)):
            response = client.patch(
                f"/api/agents/{agent['id']}", json={"parentId": new_parent["id"]}
            )
            assert response.status_code == 422


async def test_a_missing_private_or_deleted_agent_cannot_be_a_parent(tmp_path: Path, druks_db):
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    with header_client(tmp_path) as client:
        client.headers[IDENTITY_HEADER] = owner.username
        parent = client.post(
            "/api/agents", json={**AGENT, "name": "Coordinator", "isPrivate": True}
        ).json()
        child = {**AGENT, "parentId": parent["id"]}
        assert client.post("/api/agents", json=child).status_code == 422
        client.delete(f"/api/agents/{parent['id']}")
        assert client.post("/api/agents", json=child).status_code == 404
        missing = {**AGENT, "parentId": "missing"}
        assert client.post("/api/agents", json=missing).status_code == 404


async def test_an_agent_is_under_its_parent_only_while_the_parent_has_a_row_of_its_own(
    tmp_path: Path, druks_db
):
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    with header_client(tmp_path) as client:
        client.headers[IDENTITY_HEADER] = owner.username
        parent = client.post("/api/agents", json={**AGENT, "name": "Coordinator"}).json()
        child = client.post("/api/agents", json={**AGENT, "parentId": parent["id"]}).json()
        parent_url = f"/api/agents/{parent['id']}"
        child_url = f"/api/agents/{child['id']}"
        client.patch(parent_url, json={"isPrivate": True})
        assert client.get(child_url).json()["parentId"] is None
        under_parent = client.patch(child_url, json={"parentId": parent["id"]})
        assert under_parent.json()["parentId"] is None
        edit = client.patch(child_url, json={"parentId": None, "description": "Check the change."})
        assert edit.status_code == 200
        other = client.post("/api/agents", json={**AGENT, "name": "Other"}).json()
        moved = client.patch(parent_url, json={"isPrivate": False, "parentId": other["id"]})
        assert moved.json()["parentId"] == other["id"]
        assert client.get(child_url).json()["parentId"] is None
        client.patch(parent_url, json={"parentId": None})
        assert client.get(child_url).json()["parentId"] == parent["id"]
        client.delete(parent_url)
        assert client.get(child_url).json()["parentId"] is None


async def test_two_agents_never_name_each_other_as_parent(tmp_path: Path, druks_db):
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    with header_client(tmp_path) as client:
        client.headers[IDENTITY_HEADER] = owner.username
        parent = client.post("/api/agents", json={**AGENT, "name": "Coordinator"}).json()
        child = client.post("/api/agents", json={**AGENT, "parentId": parent["id"]}).json()
        parent_url = f"/api/agents/{parent['id']}"
        client.patch(parent_url, json={"isPrivate": True})
        swapped = client.patch(parent_url, json={"isPrivate": False, "parentId": child["id"]})
        assert swapped.json()["parentId"] == child["id"]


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
            "/api/apps/core/uploads", files={"file": ("face.png", b"png")}, headers=headers
        ).json()
        created = client.post(
            "/api/agents",
            json={
                **AGENT,
                "picture": picture["id"],
                "channels": [{"source": "slack", "roomId": "C1"}],
            },
            headers=headers,
        )
        rooms = client.get("/api/agents/rooms", headers=headers)
        forbidden = client.post(
            "/api/agents",
            json={**AGENT, "name": "Other", "channels": [{"source": "slack", "roomId": "C1"}]},
            headers={IDENTITY_HEADER: member.username},
        )

    assert created.status_code == 201
    assert created.json()["picture"]["id"] == picture["id"]
    assert created.json()["channels"][0]["roomId"] == "C1"
    assert rooms.json() == [
        {"id": "C1", "name": "security", "agentId": created.json()["id"], "agentName": "Reviewer"}
    ]
    assert forbidden.status_code == 403


async def test_two_agents_can_wait_for_a_whatsapp_number(druks_db, druks_client):
    draft = AgentDraft.model_validate(AGENT)
    agent = await Agent.create(druks_db, owner=None, **draft.model_dump())
    agent.channels.append(AgentChannel(source="whatsapp"))
    await druks_db.flush()

    response = await druks_client.post(
        "/api/agents", json={**AGENT, "name": "Other", "channels": [{"source": "whatsapp"}]}
    )

    assert response.status_code == 201
    assert response.json()["channels"][0]["connectionId"] is None


async def test_an_owner_can_save_an_agent_while_its_phone_channel_waits(
    tmp_path, manifests, declared_services, druks_db
):
    await load_records(manifests, druks_db, "bookings", GUEST_SHELVES)
    await Account.get_or_create(druks_db, "admin@example.com")
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    draft = AgentDraft.model_validate(AGENT)
    agent = await Agent.create(druks_db, owner=owner, **draft.model_dump())
    phone = AgentChannel(source="call", instructions="Ask for a date.", guest_apps=["bookings"])
    agent.channels.append(phone)
    await druks_db.flush()

    with header_client(tmp_path) as client:
        client.headers[IDENTITY_HEADER] = owner.username
        response = client.patch(f"/api/agents/{agent.id}", json={"description": "Take bookings."})

    assert response.status_code == 200
    assert response.json()["channels"] == [
        {
            "id": phone.id,
            "source": "call",
            "roomId": None,
            "connectionId": None,
            "instructions": "Ask for a date.",
            "guestApps": ["bookings"],
        }
    ]


async def test_a_private_agent_cannot_wait_for_a_slack_channel(druks_client):
    response = await druks_client.post(
        "/api/agents", json={**AGENT, "isPrivate": True, "channels": [{"source": "slack"}]}
    )

    assert response.status_code == 422
    assert response.json()["detail"] == "Only an agent for Everyone can have a channel."


async def test_a_save_cannot_clear_the_address_of_a_channel(druks_db, druks_client):
    agent = (await druks_client.post("/api/agents", json=AGENT)).json()
    druks_db.add(AgentChannel(agent_id=agent["id"], source="slack", room_id="C1"))
    await druks_db.flush()

    response = await druks_client.patch(
        f"/api/agents/{agent['id']}", json={"channels": [{"source": "slack"}]}
    )

    assert response.status_code == 422
    assert response.json()["detail"] == (
        "This channel has an address. Select another address or remove the channel."
    )


async def test_only_an_admin_can_list_apps_with_guest_records(
    tmp_path, manifests, declared_services, druks_db
):
    (manifests / "team.yaml").write_text(APP_FILE.replace("peer_tracker", "team") + RECORDS)
    await load_records(manifests, druks_db, "guest_books", GUEST_SHELVES)
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    member = await Account.get_or_create(druks_db, "member@example.com")

    with header_client(tmp_path) as client:
        apps = client.get("/api/agents/guest-apps", headers={IDENTITY_HEADER: admin.username})
        denied = client.get("/api/agents/guest-apps", headers={IDENTITY_HEADER: member.username})

    assert apps.json() == [{"name": "guest_books", "title": "Guest Books"}]
    assert denied.status_code == 403


async def test_a_slack_channel_refuses_guest_apps(druks_client):
    channel = {"source": "slack", "roomId": "C1", "guestApps": ["books"]}
    response = await druks_client.post("/api/agents", json={**AGENT, "channels": [channel]})

    assert response.status_code == 422
    assert "Slack answers the team. Remove the guest apps." in response.text


async def test_a_number_refuses_an_app_without_guest_records(druks_client):
    channel = {"source": "call", "sid": "PN1", "guestApps": ["field_notes"]}
    response = await druks_client.post("/api/agents", json={**AGENT, "channels": [channel]})

    assert response.status_code == 422
    assert response.json()["detail"] == (
        "Guests cannot use 'field_notes'. Choose an app with a guest field."
    )


async def test_a_phone_channel_cannot_take_a_connection_from_outside_the_agent(
    druks_db, druks_client
):
    channel = {"source": "call", "connectionId": "another-number"}
    response = await druks_client.post("/api/agents", json={**AGENT, "channels": [channel]})

    assert response.status_code == 422
    assert response.json()["detail"] == (
        "This agent does not have that phone number. Choose a free number."
    )


async def test_only_an_admin_can_link_a_free_number_to_a_public_agent(tmp_path: Path, druks_db):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    agent = {**AGENT, "channels": [{"source": "call", "sid": "PN1"}]}

    with header_client(tmp_path) as client:
        member = client.post("/api/agents", json=agent, headers={IDENTITY_HEADER: owner.username})
        private = client.post(
            "/api/agents",
            json={**agent, "isPrivate": True},
            headers={IDENTITY_HEADER: admin.username},
        )

    assert member.status_code == 403
    assert private.json()["detail"] == "Only an agent for Everyone can have a channel."


@pytest.mark.parametrize("editor", ["owner", "admin"])
async def test_private_save_needs_no_channel_and_stops_other_accounts_schedules(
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
        with_channel = client.patch(
            url,
            json={"channels": [{"source": "slack", "roomId": "C1"}]},
            headers={IDENTITY_HEADER: admin.username},
        )
        assert with_channel.status_code == 200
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
                    agent_id=conversation.agent_id,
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
        refused = client.patch(url, json={"isPrivate": True}, headers=headers)
        client.patch(url, json={"channels": []}, headers={IDENTITY_HEADER: admin.username})
        result = client.patch(url, json={"isPrivate": True}, headers=headers)
        remaining = client.get(f"{url}/usage", headers={IDENTITY_HEADER: owner.username})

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
    assert refused.status_code == 422
    assert refused.json()["detail"] == "Only an agent for Everyone can have a channel."
    assert result.status_code == 200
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
        del query["ownerId"]
        no_owner = client.get(
            "/api/agents/billing", params={**query, "isPrivate": False}, headers=headers
        )
        refused = client.get(
            "/api/agents/billing", params={**query, "isPrivate": True}, headers=headers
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
    assert no_owner.json() == public.json()
    assert refused.status_code == 422
    assert "needs an owner" in refused.json()["detail"]
    assert shared.json() == {"method": "api_key", "providerLabel": "Anthropic", "account": None}


async def test_billing_read_explains_missing_credentials_and_the_key_a_private_agent_needs(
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
    assert "add the Anthropic API key" in key_only.json()["detail"]
    assert forbidden.status_code == 403


async def test_room_choices_are_empty_without_slack(tmp_path: Path, druks_db, monkeypatch):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    monkeypatch.setattr(
        "druks.chat.channels.slack.channel.SlackChannel.list_rooms",
        AsyncMock(side_effect=ServiceNotConnectedError("slack")),
    )
    with header_client(tmp_path) as client:
        rooms = client.get("/api/agents/rooms", headers={IDENTITY_HEADER: admin.username})

    assert rooms.status_code == 200
    assert rooms.json() == []
