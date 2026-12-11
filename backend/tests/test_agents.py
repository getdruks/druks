from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock

from conftest import IDENTITY_HEADER, header_client, seed_call, seed_note_run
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
        renamed = client.put(
            f"/api/agents/{other.json()['id']}",
            json={
                **AGENT,
                "name": "SECURITY ENGINEER",
                "ownerId": admin.id,
                "channelId": None,
                "numberId": None,
                "picture": None,
            },
            headers=headers,
        )

    assert first.status_code == 201
    assert dotted_duplicate.status_code == 422
    assert duplicate.status_code == 422
    assert renamed.status_code == 422


async def test_an_agent_gets_its_slug_from_its_name_and_a_rename_keeps_it(tmp_path: Path, druks_db):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    headers = {IDENTITY_HEADER: admin.username}

    with header_client(tmp_path) as client:
        created = client.post(
            "/api/agents", json={**AGENT, "name": " Release  Manager (v2)!"}, headers=headers
        )
        renamed = client.put(
            f"/api/agents/{created.json()['id']}",
            json={
                **AGENT,
                "name": "Shipper",
                "ownerId": admin.id,
                "channelId": None,
                "numberId": None,
                "picture": None,
            },
            headers=headers,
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


async def test_another_member_cannot_see_or_change_a_private_agent(tmp_path: Path, druks_db):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    other = await Account.get_or_create(druks_db, "other@example.com")
    owner_headers = {IDENTITY_HEADER: owner.username}
    other_headers = {IDENTITY_HEADER: other.username}

    with header_client(tmp_path) as client:
        private = client.post(
            "/api/agents", json={**AGENT, "isPrivate": True}, headers=owner_headers
        ).json()
        public = client.post(
            "/api/agents", json={**AGENT, "name": "Reviewer"}, headers=owner_headers
        ).json()
        listed_by_other = client.get("/api/agents", headers=other_headers)
        listed_by_admin = client.get("/api/agents", headers={IDENTITY_HEADER: admin.username})
        update = {
            **AGENT,
            "ownerId": owner.id,
            "channelId": None,
            "numberId": None,
            "picture": None,
        }
        private_url = f"/api/agents/{private['id']}"
        public_url = f"/api/agents/{public['id']}"
        opened_by_admin = client.get(private_url, headers={IDENTITY_HEADER: admin.username})
        private_requests = [
            client.get(private_url, headers=other_headers),
            client.put(private_url, json=update, headers=other_headers),
            client.delete(private_url, headers=other_headers),
            client.get(f"{private_url}/runs", headers=other_headers),
            client.get(f"{private_url}/schedules", headers=other_headers),
        ]
        public_requests = [
            client.put(public_url, json={**update, "name": "Reviewer"}, headers=other_headers),
            client.delete(public_url, headers=other_headers),
        ]
        deleted_by_owner = client.delete(private_url, headers=owner_headers)

    assert [agent["id"] for agent in listed_by_other.json()] == [public["id"]]
    assert [agent["id"] for agent in listed_by_admin.json()] == [public["id"]]
    assert opened_by_admin.json()["id"] == private["id"]
    assert [response.status_code for response in private_requests] == [404] * 5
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
        by_owner = client.put(
            url,
            json={
                **AGENT,
                "ownerId": other.id,
                "channelId": None,
                "numberId": None,
                "picture": None,
            },
            headers={IDENTITY_HEADER: owner.username},
        )
        by_admin = client.put(
            url,
            json={
                **AGENT,
                "ownerId": other.id,
                "channelId": None,
                "numberId": None,
                "picture": None,
            },
            headers={IDENTITY_HEADER: admin.username},
        )
        not_operators = [
            client.put(
                url,
                json={
                    **AGENT,
                    "ownerId": owner_id,
                    "channelId": None,
                    "numberId": None,
                    "picture": None,
                },
                headers={IDENTITY_HEADER: admin.username},
            )
            for owner_id in (bot.id, "no-such-id")
        ]

    assert by_owner.status_code == 403
    assert by_admin.status_code == 200
    assert by_admin.json()["ownerId"] == other.id
    assert [response.status_code for response in not_operators] == [422, 422]


async def test_only_an_admin_gives_an_agent_a_channel_the_bot_is_in(
    tmp_path: Path, druks_db, monkeypatch
):
    channels = AsyncMock(return_value=[{"id": "C1", "name": "security"}])
    monkeypatch.setattr("druks.chat.channels.slack.channel.SlackChannel.list_rooms", channels)
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    owner = await Account.get_or_create(druks_db, "owner@example.com")

    with header_client(tmp_path) as client:
        agent = client.post(
            "/api/agents", json=AGENT, headers={IDENTITY_HEADER: owner.username}
        ).json()
        url = f"/api/agents/{agent['id']}"
        update = {
            **AGENT,
            "ownerId": owner.id,
            "channelId": "C1",
            "numberId": None,
            "picture": None,
        }
        by_owner = client.put(url, json=update, headers={IDENTITY_HEADER: owner.username})
        outside = client.put(
            url,
            json={**update, "channelId": "C2", "numberId": None},
            headers={IDENTITY_HEADER: admin.username},
        )
        by_admin = client.put(url, json=update, headers={IDENTITY_HEADER: admin.username})
        # The bot has left the channel since: an edit that keeps the channel still saves.
        channels.return_value = []
        kept_by_owner = client.put(
            url, json={**update, "name": "Security"}, headers={IDENTITY_HEADER: owner.username}
        )

    assert by_owner.status_code == 403
    assert outside.status_code == 422
    assert by_admin.json()["channelId"] == "C1"
    assert kept_by_owner.json()["channelId"] == "C1"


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
        bound = {
            **AGENT,
            "ownerId": admin.id,
            "channelId": "C1",
            "numberId": None,
            "picture": None,
        }
        client.put(f"/api/agents/{first['id']}", json=bound, headers=headers)
        taken = client.put(
            f"/api/agents/{second['id']}",
            json={**bound, "name": "Writer"},
            headers=headers,
        )
        private = client.post(
            "/api/agents",
            json={
                **AGENT,
                "name": "Private reviewer",
                "channelId": "C2",
                "numberId": None,
                "isPrivate": True,
            },
            headers=headers,
        )

    assert taken.status_code == 422
    assert "Security engineer" in taken.json()["detail"]
    assert private.status_code == 422
    assert private.json()["detail"] == "Only an agent for Everyone can have a Slack channel."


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

    assert enabled_skill.status_code == 201
    assert enabled_skill.json()["skills"] == ["alpha"]
    assert disabled_skill.status_code == 422
    assert public_on_api_key_harness.status_code == 201
    assert public_on_harness_without_chat.status_code == 422
    assert private_on_api_key_harness.status_code == 422
    assert wrong_model.status_code == 422


async def test_an_agent_lists_its_runs_that_a_person_can_open(tmp_path: Path, druks_db):
    await Account.get_or_create(druks_db, "admin@example.com")
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    outsider = await Account.get_or_create(druks_db, "outsider@example.com")
    await Team.create(druks_db, name="Notes", member_ids=[owner.id], apps=["field_notes"])
    await druks_db.flush()

    with header_client(tmp_path) as client:
        agent = client.post(
            "/api/agents", json=AGENT, headers={IDENTITY_HEADER: owner.username}
        ).json()
        asked = await Conversation.create(
            druks_db, account_id=owner.id, body="Summarize", agent_id=agent["id"]
        )
        plain = await Conversation.create(druks_db, account_id=owner.id, body="Summarize")
        runs = []
        for conversation, cost in ((asked, 1.0), (asked, 2.0), (plain, 4.0)):
            run = await seed_note_run(druks_db, account_id=owner.id)
            run.conversation_id = conversation.id
            (await seed_call(druks_db, run, "summarize")).cost_usd = cost
            runs.append(run)
        runs[0].created_at = datetime.now(UTC) - timedelta(days=8)
        await druks_db.flush()
        url = f"/api/agents/{agent['id']}/runs"
        seen = client.get(url, headers={IDENTITY_HEADER: owner.username})
        hidden = client.get(url, headers={IDENTITY_HEADER: outsider.username})

    assert [
        (row["id"] if row["type"] == "run" else row["body"], row["accountUsername"])
        for row in seen.json()["runs"]
    ] == [
        (runs[1].id, owner.username),
        ("Summarize", owner.username),
        (runs[0].id, owner.username),
    ]
    # The outsider cannot use the app of the runs, but can talk to the agent.
    assert [row["body"] for row in hidden.json()["runs"]] == ["Summarize"]
    assert [
        row["agentCalls"][0]["costUsd"] for row in seen.json()["runs"] if row["type"] == "run"
    ] == [2.0, 1.0]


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
        hidden = client.get(url, headers={IDENTITY_HEADER: outsider.username})

    assert hidden.json() == []
    [shown] = listed.json()
    assert (shown["id"], shown["accountId"], shown["room"]) == (
        schedules[0].id,
        owner.id,
        "#eng",
    )
    assert shown["isEnabled"]


async def test_a_file_answers_publicly_only_while_it_is_an_agents_picture(tmp_path: Path, druks_db):
    await Account.get_or_create(druks_db, "admin@example.com")
    member = await Account.get_or_create(druks_db, "member@example.com")
    headers = {IDENTITY_HEADER: member.username}
    update = {**AGENT, "ownerId": member.id, "channelId": None, "numberId": None}

    with header_client(tmp_path) as client:
        agent = client.post("/api/agents", json=AGENT, headers=headers).json()
        uploaded = client.post(
            "/api/core/uploads", files={"file": ("face.png", b"png bytes")}, headers=headers
        ).json()
        url = f"/media/{uploaded['id']}"
        before = client.get(url)
        client.put(
            f"/api/agents/{agent['id']}",
            json={**update, "picture": uploaded["id"]},
            headers=headers,
        )
        served = client.get(url)
        client.put(f"/api/agents/{agent['id']}", json={**update, "picture": None}, headers=headers)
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
        refused = client.put(
            f"/api/agents/{agent['id']}",
            json={
                **AGENT,
                "ownerId": member.id,
                "channelId": None,
                "numberId": None,
                "picture": uploaded["id"],
            },
            headers=headers,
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
        refused = client.put(
            f"/api/agents/{agent['id']}",
            json={
                **AGENT,
                "ownerId": member.id,
                "channelId": None,
                "numberId": None,
                "picture": uploaded["id"],
            },
            headers=headers,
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
        update = {
            **AGENT,
            "ownerId": member.id,
            "channelId": None,
            "numberId": None,
            "picture": uploaded["id"],
        }
        client.put(f"/api/agents/{agent['id']}", json=update, headers=headers)
        saved = client.put(
            f"/api/agents/{agent['id']}",
            json={**update, "description": "Reviews every change."},
            headers={IDENTITY_HEADER: admin.username},
        )

    assert saved.status_code == 200
    assert saved.json()["picture"]["id"] == uploaded["id"]
