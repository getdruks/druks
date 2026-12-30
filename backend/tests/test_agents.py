from pathlib import Path
from unittest.mock import AsyncMock

from conftest import IDENTITY_HEADER, header_client
from druks.accounts.enums import AccountKind
from druks.accounts.models import Account
from druks.chat.enums import ConversationKind
from druks.chat.models import Conversation
from druks.schedules.models import Schedule
from druks.skills.datastructures import InstalledSkill
from druks.skills.models import Skill, SkillCollection
from druks.teams.models import Team

AGENT = {
    "name": "Security engineer",
    "description": "Reviews changes for security problems.",
    "instructions": "Read the diff. Name each risk.",
    "skills": [],
    "services": [],
    "harness": "claude",
    "model": "anthropic/claude-opus-4-7",
    "isPrivate": False,
}


async def test_a_member_creates_an_agent_and_owns_it(tmp_path: Path, druks_db):
    await Account.get_or_create(druks_db, "admin@example.com")
    member = await Account.get_or_create(druks_db, "member@example.com")
    headers = {IDENTITY_HEADER: member.username}

    with header_client(tmp_path) as client:
        created = client.post("/api/agents", json={**AGENT, "isPrivate": True}, headers=headers)
        listed = client.get("/api/agents", headers=headers)

    assert created.status_code == 201
    assert created.json()["ownerId"] == member.id
    assert [agent["id"] for agent in listed.json()] == [created.json()["id"]]


async def test_a_save_changes_and_clears_the_effort_of_an_agent(tmp_path: Path, druks_db):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    headers = {IDENTITY_HEADER: admin.username}

    with header_client(tmp_path) as client:
        created = client.post("/api/agents", json={**AGENT, "effort": "max"}, headers=headers)
        url = f"/api/agents/{created.json()['id']}"
        changed = client.patch(url, json={"effort": "low"}, headers=headers)
        listed = client.get("/api/agents", headers=headers).json()
        cleared = client.patch(url, json={"effort": None}, headers=headers)

    assert created.json()["effort"] == "max"
    assert changed.json()["effort"] == "low"
    assert [agent["effort"] for agent in listed] == ["low"]
    assert (cleared.status_code, cleared.json()["effort"]) == (200, None)


async def test_an_effort_is_one_of_the_five_levels(tmp_path: Path, druks_db):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    headers = {IDENTITY_HEADER: admin.username}
    refused = {**AGENT, "name": "Reviewer", "effort": "extreme"}

    with header_client(tmp_path) as client:
        agent = client.post("/api/agents", json=AGENT, headers=headers).json()
        responses = [
            client.post("/api/agents", json=refused, headers=headers),
            client.patch(f"/api/agents/{agent['id']}", json={"effort": "extreme"}, headers=headers),
            client.post(
                "/api/agents/previews",
                json={"draft": {**refused, "ownerId": admin.id}},
                headers=headers,
            ),
        ]

    assert [response.status_code for response in responses] == [422, 422, 422]


async def test_agent_names_are_unique_in_any_case(tmp_path: Path, druks_db):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    headers = {IDENTITY_HEADER: admin.username}

    with header_client(tmp_path) as client:
        first = client.post("/api/agents", json=AGENT, headers=headers)
        other = client.post("/api/agents", json={**AGENT, "name": "İnspector"}, headers=headers)
        dotted_duplicate = client.post(
            "/api/agents", json={**AGENT, "name": "İnspector"}, headers=headers
        )
        duplicate = client.post(
            "/api/agents",
            json={**AGENT, "name": "security engineer"},
            headers=headers,
        )
        renamed = client.patch(
            f"/api/agents/{other.json()['id']}", json={"name": "SECURITY ENGINEER"}, headers=headers
        )

    assert first.status_code == 201
    assert dotted_duplicate.status_code == 422
    assert duplicate.status_code == 422
    assert renamed.status_code == 422


async def test_a_member_saves_around_the_channel_of_an_admin(tmp_path: Path, druks_db, monkeypatch):
    monkeypatch.setattr(
        "druks.chat.channels.slack.channel.SlackChannel.list_rooms",
        AsyncMock(return_value=[{"id": "C1", "name": "security"}]),
    )
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    headers = {IDENTITY_HEADER: owner.username}
    channel = {"source": "slack", "roomId": "C1", "instructions": "Be brief."}

    with header_client(tmp_path) as client:
        agent = client.post("/api/agents", json=AGENT, headers=headers).json()
        url = f"/api/agents/{agent['id']}"
        client.patch(url, json={"channels": [channel]}, headers={IDENTITY_HEADER: admin.username})
        saved = client.patch(url, json={"description": "Reviews every change."}, headers=headers)

    assert saved.json()["description"] == "Reviews every change."
    assert saved.json()["ownerId"] == owner.id
    [kept] = saved.json()["channels"]
    assert (kept["roomId"], kept["instructions"]) == ("C1", "Be brief.")


async def test_a_save_refuses_a_null_name_and_a_field_that_it_does_not_know(
    tmp_path: Path, druks_db
):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    headers = {IDENTITY_HEADER: admin.username}

    with header_client(tmp_path) as client:
        agent = client.post("/api/agents", json=AGENT, headers=headers).json()
        refused = [
            client.patch(f"/api/agents/{agent['id']}", json=change, headers=headers)
            for change in ({"name": None}, {"is_private": True})
        ]

    assert [response.status_code for response in refused] == [422, 422]


async def test_an_agent_gets_its_slug_from_its_name_and_a_rename_keeps_it(tmp_path: Path, druks_db):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    headers = {IDENTITY_HEADER: admin.username}

    with header_client(tmp_path) as client:
        created = client.post(
            "/api/agents", json={**AGENT, "name": " Release  Manager (v2)!"}, headers=headers
        )
        renamed = client.patch(
            f"/api/agents/{created.json()['id']}", json={"name": "Shipper"}, headers=headers
        )

    assert created.json()["slug"] == "release-manager-v2"
    assert (renamed.json()["name"], renamed.json()["slug"]) == ("Shipper", "release-manager-v2")


async def test_a_slug_is_unique_among_the_live_agents(tmp_path: Path, druks_db):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    headers = {IDENTITY_HEADER: admin.username}
    release_manager = {**AGENT, "name": "Release-Manager"}

    with header_client(tmp_path) as client:
        first = client.post(
            "/api/agents", json={**AGENT, "name": "Release manager"}, headers=headers
        )
        taken = client.post("/api/agents", json=release_manager, headers=headers)
        client.delete(f"/api/agents/{first.json()['id']}", headers=headers)
        freed = client.post("/api/agents", json=release_manager, headers=headers)

    assert taken.status_code == 422
    assert taken.json()["detail"] == (
        "The name 'Release-Manager' gives the slug 'release-manager', and another agent has "
        "that slug. Give the agent another name."
    )
    assert freed.status_code == 201


async def test_only_the_owner_sees_or_changes_a_private_agent(tmp_path: Path, druks_db):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    other = await Account.get_or_create(druks_db, "other@example.com")
    owner_headers = {IDENTITY_HEADER: owner.username}
    other_headers = {IDENTITY_HEADER: other.username}
    admin_headers = {IDENTITY_HEADER: admin.username}

    with header_client(tmp_path) as client:
        private = client.post(
            "/api/agents", json={**AGENT, "isPrivate": True}, headers=owner_headers
        ).json()
        public = client.post(
            "/api/agents", json={**AGENT, "name": "Reviewer"}, headers=owner_headers
        ).json()
        listed_by_other = client.get("/api/agents", headers=other_headers)
        listed_by_admin = client.get("/api/agents", headers=admin_headers)
        update = {"description": "Reviews every change."}
        private_url = f"/api/agents/{private['id']}"
        public_url = f"/api/agents/{public['id']}"
        schedule = {"task": "Check releases", "for_each": [], "cron": "0 9 * * *"}
        private_requests = [
            response
            for headers in (other_headers, admin_headers)
            for response in (
                client.get(private_url, headers=headers),
                client.patch(private_url, json=update, headers=headers),
                client.delete(private_url, headers=headers),
                client.get(f"{private_url}/conversations", headers=headers),
                client.get(f"{private_url}/schedules", headers=headers),
                client.post(f"{private_url}/schedules", json=schedule, headers=headers),
            )
        ]
        public_requests = [
            client.patch(public_url, json=update, headers=other_headers),
            client.delete(public_url, headers=other_headers),
        ]
        deleted_by_owner = client.delete(private_url, headers=owner_headers)

    assert [agent["id"] for agent in listed_by_other.json()] == [public["id"]]
    assert [agent["id"] for agent in listed_by_admin.json()] == [public["id"]]
    assert [response.status_code for response in private_requests] == [404] * 12
    assert [response.status_code for response in public_requests] == [403, 403]
    assert deleted_by_owner.status_code == 204


async def test_only_an_admin_changes_the_owner(tmp_path: Path, druks_db):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    other = await Account.get_or_create(druks_db, "other@example.com")
    bot = await Account.create_for_bot(druks_db, AccountKind.BOT)

    with header_client(tmp_path) as client:
        agent = client.post(
            "/api/agents", json=AGENT, headers={IDENTITY_HEADER: owner.username}
        ).json()
        url = f"/api/agents/{agent['id']}"
        update = {"ownerId": other.id}
        by_owner = client.patch(url, json=update, headers={IDENTITY_HEADER: owner.username})
        by_admin = client.patch(url, json=update, headers={IDENTITY_HEADER: admin.username})
        not_operators = [
            client.patch(url, json={"ownerId": owner_id}, headers={IDENTITY_HEADER: admin.username})
            for owner_id in (bot.id, "no-such-id")
        ]

    assert by_owner.status_code == 403
    assert by_admin.status_code == 200
    assert by_admin.json()["ownerId"] == other.id
    assert [response.status_code for response in not_operators] == [422, 422]


async def test_only_an_admin_gives_an_agent_a_channel_the_bot_is_in(
    tmp_path: Path, druks_db, monkeypatch
):
    rooms = AsyncMock(return_value=[{"id": "C1", "name": "security"}])
    monkeypatch.setattr("druks.chat.channels.slack.channel.SlackChannel.list_rooms", rooms)
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    owner = await Account.get_or_create(druks_db, "owner@example.com")

    with header_client(tmp_path) as client:
        agent = client.post(
            "/api/agents", json=AGENT, headers={IDENTITY_HEADER: owner.username}
        ).json()
        url = f"/api/agents/{agent['id']}"
        channel = {"source": "slack", "roomId": "C1"}
        update = {"channels": [channel]}
        by_owner = client.patch(url, json=update, headers={IDENTITY_HEADER: owner.username})
        outside = client.patch(
            url,
            json={"channels": [{"source": "slack", "roomId": "C2"}]},
            headers={IDENTITY_HEADER: admin.username},
        )
        by_admin = client.patch(url, json=update, headers={IDENTITY_HEADER: admin.username})
        rooms.return_value = []
        changed_by_owner = client.patch(
            url,
            json={"channels": [{**channel, "instructions": "Be brief."}]},
            headers={IDENTITY_HEADER: owner.username},
        )
        kept_by_owner = client.patch(
            url, json={**update, "name": "Security"}, headers={IDENTITY_HEADER: owner.username}
        )

    assert by_owner.status_code == 403
    assert outside.status_code == 422
    assert by_admin.json()["channels"][0]["roomId"] == "C1"
    assert kept_by_owner.json()["channels"][0]["roomId"] == "C1"
    assert changed_by_owner.status_code == 403


async def test_a_save_replaces_the_agents_channels(tmp_path: Path, druks_db, monkeypatch):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    headers = {IDENTITY_HEADER: admin.username}
    monkeypatch.setattr(
        "druks.chat.channels.slack.channel.SlackChannel.list_rooms",
        AsyncMock(return_value=[{"id": "C1", "name": "help"}, {"id": "C2", "name": "desk"}]),
    )
    monkeypatch.setattr(
        "druks.chat.channels.slack.channel.SlackChannel.list_channel_names",
        AsyncMock(return_value={"C2": "desk"}),
    )
    with header_client(tmp_path) as client:
        agent = client.post(
            "/api/agents",
            json={**AGENT, "channels": [{"source": "slack", "roomId": "C1"}]},
            headers=headers,
        ).json()
        url = f"/api/agents/{agent['id']}"
        channel = {"source": "slack", "roomId": "C2", "instructions": "Keep it short."}
        client.patch(url, json={"ownerId": owner.id, "channels": [channel]}, headers=headers)
        saved = client.get(url, headers={IDENTITY_HEADER: owner.username}).json()
        client.patch(url, json={"channels": []}, headers=headers)
        cleared = client.get(url, headers=headers)

    assert saved["channels"] == [
        {
            **channel,
            "id": agent["channels"][0]["id"],
            "name": "#desk",
            "connectionId": None,
            "guestApps": [],
        }
    ]
    assert cleared.json()["channels"] == []


async def test_an_agent_cannot_have_two_slack_channels(tmp_path: Path, druks_db, monkeypatch):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    monkeypatch.setattr(
        "druks.chat.channels.slack.channel.SlackChannel.list_rooms",
        AsyncMock(return_value=[{"id": "C1", "name": "help"}, {"id": "C2", "name": "desk"}]),
    )
    channels = [{"source": "slack", "roomId": room} for room in ("C1", "C2")]
    with header_client(tmp_path) as client:
        response = client.post(
            "/api/agents",
            json={**AGENT, "channels": channels},
            headers={IDENTITY_HEADER: admin.username},
        )

    assert response.status_code == 422
    assert response.json()["detail"] == "Two channels have the same source. Choose one."


async def test_a_channel_has_one_agent_and_only_a_public_one(tmp_path: Path, druks_db, monkeypatch):
    monkeypatch.setattr(
        "druks.chat.channels.slack.channel.SlackChannel.list_rooms",
        AsyncMock(
            return_value=[{"id": "C1", "name": "security"}, {"id": "C2", "name": "releases"}]
        ),
    )
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    headers = {IDENTITY_HEADER: admin.username}

    with header_client(tmp_path) as client:
        first = client.post("/api/agents", json=AGENT, headers=headers).json()
        second = client.post(
            "/api/agents", json={**AGENT, "name": "Writer"}, headers=headers
        ).json()
        bound = {"channels": [{"source": "slack", "roomId": "C1"}]}
        client.patch(f"/api/agents/{first['id']}", json=bound, headers=headers)
        taken = client.patch(f"/api/agents/{second['id']}", json=bound, headers=headers)
        private = client.post(
            "/api/agents",
            json={
                **AGENT,
                "name": "Private reviewer",
                "channels": [{"source": "slack", "roomId": "C2"}],
                "isPrivate": True,
            },
            headers=headers,
        )

    assert taken.status_code == 422
    assert "Security engineer" in taken.json()["detail"]
    assert private.status_code == 422
    assert private.json()["detail"] == "Only an agent for Everyone can have a channel."


async def test_an_agent_takes_enabled_skills_and_a_harness_that_runs_it(tmp_path: Path, druks_db):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    headers = {IDENTITY_HEADER: admin.username}
    await SkillCollection.create(
        druks_db,
        source="https://github.com/o/r",
        name="o/r",
        skills=[
            InstalledSkill(name="alpha", description="one", path="/p/alpha", content_hash="a"),
            InstalledSkill(name="beta", description="two", path="/p/beta", content_hash="b"),
        ],
    )
    (await Skill.get(druks_db, "beta")).enabled = False
    await druks_db.flush()

    with header_client(tmp_path) as client:
        enabled_skill = client.post(
            "/api/agents", json={**AGENT, "skills": ["alpha"]}, headers=headers
        )
        disabled_skill = client.post(
            "/api/agents",
            json={**AGENT, "name": "Reviewer", "skills": ["beta"]},
            headers=headers,
        )
        public_on_api_key_harness = client.post(
            "/api/agents",
            json={**AGENT, "name": "Reviewer", "harness": "opencode"},
            headers=headers,
        )
        public_on_harness_without_chat = client.post(
            "/api/agents",
            json={**AGENT, "name": "Pi", "harness": "pi"},
            headers=headers,
        )
        private_on_api_key_harness = client.post(
            "/api/agents",
            json={**AGENT, "name": "Tester", "harness": "opencode", "isPrivate": True},
            headers=headers,
        )
        wrong_model = client.post(
            "/api/agents",
            json={**AGENT, "name": "Planner", "harness": "claude", "model": "openai/gpt-5.5"},
            headers=headers,
        )
        (await Skill.get(druks_db, "alpha")).enabled = False
        await druks_db.flush()
        renamed = client.patch(
            f"/api/agents/{enabled_skill.json()['id']}", json={"name": "Auditor"}, headers=headers
        )

    # A save checks only what it changes.
    assert (renamed.status_code, renamed.json()["skills"]) == (200, ["alpha"])
    assert enabled_skill.status_code == 201
    assert enabled_skill.json()["skills"] == ["alpha"]
    assert disabled_skill.status_code == 422
    assert public_on_api_key_harness.status_code == 201
    assert public_on_harness_without_chat.status_code == 422
    assert private_on_api_key_harness.status_code == 201
    assert wrong_model.status_code == 422


async def test_an_agent_lists_the_schedules_set_in_its_conversations(
    tmp_path: Path, druks_db, monkeypatch
):
    await Account.get_or_create(druks_db, "admin@example.com")
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    member = await Account.get_or_create(druks_db, "member@example.com")
    outsider = await Account.get_or_create(druks_db, "outsider@example.com")
    await Team.create(
        druks_db, name="Notes", member_ids=[owner.id, member.id], apps=["field_notes"]
    )
    await druks_db.flush()

    with header_client(tmp_path) as client:
        agent = client.post(
            "/api/agents", json=AGENT, headers={IDENTITY_HEADER: owner.username}
        ).json()
        schedules = []
        for agent_id in (agent["id"], None):
            conversation = await Conversation.create(
                druks_db, account_id=owner.id, body="Scan payments", agent_id=agent_id
            )
            # The schedule reports in its conversation at the top of a room.
            conversation.kind, conversation.title = ConversationKind.SCHEDULE, "#eng"
            conversation.source, conversation.thread_id = "slack", "C1"
            schedule = await Schedule.create(
                druks_db,
                account=owner,
                conversation_id=conversation.id,
                tool="field_notes_jot_note",
                arguments={"body": "Scan payments"},
                for_each=[{"body": "Contoso"}],
                cron="0 9 * * *",
                tool_names=["field_notes_jot_note"],
            )
            schedules.append(schedule)
        monkeypatch.setattr(
            "dbos.DBOS.list_schedules_async",
            AsyncMock(
                return_value=[{"schedule_name": schedules[0].schedule_name, "status": "ACTIVE"}]
            ),
        )
        url = f"/api/agents/{agent['id']}/schedules"
        listed = client.get(url, headers={IDENTITY_HEADER: member.username})
        refused = client.get(
            f"/api/schedules/{schedules[0].id}/runs", headers={IDENTITY_HEADER: member.username}
        )
        hidden = client.get(url, headers={IDENTITY_HEADER: outsider.username})

    assert hidden.json() == []
    [shown] = listed.json()
    assert (shown["id"], shown["accountId"], shown["room"]) == (
        schedules[0].id,
        owner.id,
        "#eng",
    )
    assert shown["isEnabled"]
    assert not shown["forEach"] and not shown["results"] and not shown["arguments"]
    assert refused.status_code == 404


async def test_a_file_answers_publicly_only_while_it_is_an_agents_picture(tmp_path: Path, druks_db):
    await Account.get_or_create(druks_db, "admin@example.com")
    member = await Account.get_or_create(druks_db, "member@example.com")
    headers = {IDENTITY_HEADER: member.username}

    with header_client(tmp_path) as client:
        agent = client.post("/api/agents", json=AGENT, headers=headers).json()
        uploaded = client.post(
            "/api/core/uploads", files={"file": ("face.png", b"png bytes")}, headers=headers
        ).json()
        url = f"/media/{uploaded['id']}"
        before = client.get(url)
        agent_url = f"/api/agents/{agent['id']}"
        client.patch(agent_url, json={"picture": uploaded["id"]}, headers=headers)
        served = client.get(url)
        client.patch(agent_url, json={"picture": None}, headers=headers)
        removed = client.get(url)

    assert [before.status_code, served.status_code, removed.status_code] == [404, 200, 404]
    assert served.content == b"png bytes"


async def test_a_picture_must_be_a_png_jpg_or_gif(tmp_path: Path, druks_db):
    await Account.get_or_create(druks_db, "admin@example.com")
    member = await Account.get_or_create(druks_db, "member@example.com")
    headers = {IDENTITY_HEADER: member.username}

    with header_client(tmp_path) as client:
        agent = client.post("/api/agents", json=AGENT, headers=headers).json()
        uploaded = client.post(
            "/api/core/uploads", files={"file": ("face.svg", b"<svg/>")}, headers=headers
        ).json()
        refused = client.patch(
            f"/api/agents/{agent['id']}", json={"picture": uploaded["id"]}, headers=headers
        )

    assert refused.status_code == 422


async def test_a_picture_must_be_a_file_the_editor_uploaded(tmp_path: Path, druks_db):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    member = await Account.get_or_create(druks_db, "member@example.com")
    headers = {IDENTITY_HEADER: member.username}

    with header_client(tmp_path) as client:
        agent = client.post("/api/agents", json=AGENT, headers=headers).json()
        uploaded = client.post(
            "/api/core/uploads",
            files={"file": ("face.png", b"png bytes")},
            headers={IDENTITY_HEADER: admin.username},
        ).json()
        refused = client.patch(
            f"/api/agents/{agent['id']}", json={"picture": uploaded["id"]}, headers=headers
        )

    assert refused.status_code == 422


async def test_an_admin_saves_a_members_agent_and_keeps_its_picture(tmp_path: Path, druks_db):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    member = await Account.get_or_create(druks_db, "member@example.com")
    headers = {IDENTITY_HEADER: member.username}

    with header_client(tmp_path) as client:
        agent = client.post("/api/agents", json=AGENT, headers=headers).json()
        uploaded = client.post(
            "/api/core/uploads", files={"file": ("face.png", b"png bytes")}, headers=headers
        ).json()
        url = f"/api/agents/{agent['id']}"
        client.patch(url, json={"picture": uploaded["id"]}, headers=headers)
        saved = client.patch(
            url,
            json={"description": "Reviews every change."},
            headers={IDENTITY_HEADER: admin.username},
        )

    assert saved.status_code == 200
    assert saved.json()["picture"]["id"] == uploaded["id"]
