import hashlib
import sys
from pathlib import Path

import pytest
import yaml
from conftest import IDENTITY_HEADER, header_app, install_manifests, read_installed
from druks import cli
from druks.accounts.models import Account
from druks.agents.models import Agent, AgentChannel
from druks.apps import loader
from druks.manifests import check, spec
from druks.manifests.exceptions import ManifestError
from druks.manifests.files import ManifestFile
from druks.mcp.enums import IdentityMode
from druks.mcp.models import McpServer
from druks.registry import get_workflow
from druks.skills.datastructures import InstalledSkill
from druks.skills.models import SkillCollection
from druks.testing import asgi_client
from druks.user_settings.models import InstallationSettings
from test_agents import AGENT
from test_manifest_apps import GUEST_SHELVES, load_records
from test_whatsapp import bot_account, link

ADMIN = "admin@example.com"


def agent_file(name: str, label: str, *keys: str) -> str:
    return "\n".join(
        (
            "---",
            "apiVersion: druks/v1",
            "kind: Agent",
            f"name: {name}",
            f"label: {label}",
            "description: Ships releases.",
            *keys,
            "---",
            "",
            "Check the build.",
            "",
        )
    )


RELEASE = agent_file("release-manager", "Release manager")


@pytest.fixture
async def client(tmp_path, druks_db):
    async with asgi_client(header_app(tmp_path)) as client:
        client.headers[IDENTITY_HEADER] = ADMIN
        yield client


@pytest.fixture
async def file_agent(manifests, druks_db, client):
    (manifests / "release.md").write_text(RELEASE)
    await Account.get_or_create(druks_db, ADMIN)
    await load_agents(manifests, druks_db)
    [agent] = (await client.get("/api/agents")).json()
    return agent


@pytest.fixture
async def circle_agents(manifests, druks_db, client):
    for name, parent in (("a", "b"), ("b", "c"), ("c", "a")):
        (manifests / f"{name}.md").write_text(agent_file(name, name.upper(), f"parent: {parent}"))
    await Account.get_or_create(druks_db, ADMIN)
    await load_agents(manifests, druks_db)
    return {agent["slug"]: agent for agent in (await client.get("/api/agents")).json()}


async def load_agents(manifests, session) -> None:
    """Install the files of ``manifests`` and start Druks."""
    await install_manifests(manifests)
    await Agent.load_files(session)


async def list_problems(client) -> dict[str, str]:
    updates = (await client.get("/api/inbox/updates")).json()
    return {item["file"]: item["problems"][0] for item in updates if item.get("kind") == "Agent"}


@pytest.mark.parametrize("line_end", ["\n", "\r\n"])
def test_an_agent_file_keeps_its_keys_and_its_markdown(manifests, line_end):
    manifest = spec.Agent(
        apiVersion="druks/v1",
        kind="Agent",
        name="release-manager",
        label="Release manager",
        description='Ship releases: say "ready".',
        skills=["notes"],
        services=["mail"],
        parent="release-lead",
        instructions="## Check\n\nRead the notes.\n\n---\n\nShip the release.",
    )
    text = manifest.get_text().replace("\n", line_end)
    (manifests / "manager.md").write_bytes(text.encode())
    [file] = ManifestFile.read_folder(manifests)
    assert (file.manifest, file.problems) == (manifest, [])


def test_the_command_checks_only_the_shape_of_each_given_agent_file(manifests, monkeypatch, capsys):
    path = manifests / "review.md"
    text = """\
---
apiVersion: druks/v1
kind: Agent
name: reviewer
label: Reviewer
description: Reviews changes.
skills: [unknown]
channels:
  phone: {apps: [unknown]}
parent: lead
---

Review the change.
"""
    path.write_text(text)
    other_path = manifests / "other.md"
    other_path.write_text(text)
    command = ["druks", "check", "manifest", "--installation", str(manifests), str(path)]
    monkeypatch.setattr(sys, "argv", command)
    cli.main()
    assert capsys.readouterr().out == f"{path}: ok\n"
    monkeypatch.setattr(sys, "argv", [*command, str(other_path)])
    with pytest.raises(SystemExit, match="More than one file names the agent 'reviewer'"):
        cli.main()
    monkeypatch.setattr(sys, "argv", command)
    path.write_text(text.replace("parent: lead", "parent: reviewer"))
    with pytest.raises(SystemExit, match="own parent"):
        cli.main()


@pytest.mark.parametrize(
    ("channels", "reason"),
    [
        ("{call: {}}", "channels.call.[key]: Input should be 'phone', 'whatsapp' or 'slack'"),
        ("{phone: }", "channels.phone: Input should be a valid dictionary"),
        ("{phone: {number: '123'}}", "channels.phone.number: The format has no key 'number'"),
        ("{slack: {apps: [desk]}}", "Slack answers the team. Remove apps."),
    ],
)
def test_an_agent_file_refuses_a_wrong_channel(channels, reason):
    with pytest.raises(ManifestError) as error:
        check.parse_file(
            Path("desk.md"), agent_file("front-desk", "Front desk", f"channels: {channels}")
        )
    assert reason in str(error.value)


async def test_a_new_agent_gets_its_channels_without_addresses(
    manifests, declared_services, druks_db
):
    await load_records(manifests, druks_db, "desk_bookings", GUEST_SHELVES)
    (manifests / "desk.md").write_text(
        agent_file(
            "front-desk",
            "Front desk",
            "channels:",
            "  phone:",
            "    instructions: Ask one question at a time.",
            "    apps: [desk_bookings, desk_bookings]",
            "  whatsapp: {}",
            "  slack: {instructions: Answer in the thread.}",
        )
    )

    await load_agents(manifests, druks_db)

    agent = await Agent.get_for_slug(druks_db, "front-desk")
    assert {
        channel.source: (
            channel.instructions,
            channel.guest_apps,
            channel.room_id,
            channel.connection_id,
        )
        for channel in agent.channels
    } == {
        "call": ("Ask one question at a time.", ["desk_bookings"], None, None),
        "whatsapp": ("", [], None, None),
        "slack": ("Answer in the thread.", [], None, None),
    }


async def test_a_file_changes_the_instructions_and_guest_apps_but_keeps_the_number(
    manifests, declared_services, druks_db, file_agent
):
    await load_records(manifests, druks_db, "visits", GUEST_SHELVES)
    number = await link(druks_db, await bot_account(druks_db))
    agent = await druks_db.get(Agent, file_agent["id"])
    agent.channels.append(
        AgentChannel(source="whatsapp", connection_id=number.id, instructions="Ask for a name.")
    )
    await druks_db.flush()
    (manifests / "release.md").write_text(
        agent_file(
            "release-manager",
            "Release manager",
            "channels:",
            "  whatsapp: {instructions: Ask for a date., apps: [visits]}",
        )
    )

    await load_agents(manifests, druks_db)

    [channel] = agent.channels
    assert (channel.instructions, channel.guest_apps, channel.connection_id) == (
        "Ask for a date.",
        ["visits"],
        number.id,
    )


async def test_a_start_keeps_the_channel_that_the_file_omits(manifests, druks_db, file_agent):
    agent = await druks_db.get(Agent, file_agent["id"])
    slack = AgentChannel(source="slack", room_id="C1", instructions="Answer in the thread.")
    agent.channels.append(slack)
    await druks_db.flush()
    (manifests / "release.md").write_text(
        agent_file("release-manager", "Release manager", "channels: {phone: {}}")
    )

    await load_agents(manifests, druks_db)

    assert agent.get_channel("call")
    assert agent.get_channel("slack") is slack
    assert (slack.room_id, slack.instructions) == ("C1", "Answer in the thread.")


async def test_an_unavailable_guest_app_refuses_the_whole_file(
    manifests, druks_db, client, file_agent
):
    agent = await druks_db.get(Agent, file_agent["id"])
    agent.channels.append(AgentChannel(source="slack", room_id="C1", instructions="Ask first."))
    await druks_db.flush()
    (manifests / "release.md").write_text(
        agent_file(
            "release-manager",
            "Shipper",
            "channels:",
            "  slack: {}",
            "  phone: {apps: [missing]}",
        )
    )

    await load_agents(manifests, druks_db)

    [slack] = agent.channels
    assert (agent.name, slack.instructions) == ("Release manager", "Ask first.")
    assert await list_problems(client) == {
        "release.md": "Guests cannot use 'missing'. Choose an app with a guest field."
    }


async def test_updates_lists_each_channel_that_waits_even_when_the_file_omits_it(
    druks_db, client, file_agent
):
    agent = await druks_db.get(Agent, file_agent["id"])
    agent.channels.extend(
        [AgentChannel(source="call"), AgentChannel(source="whatsapp"), AgentChannel(source="slack")]
    )
    await druks_db.flush()

    [update] = (await client.get("/api/inbox/updates")).json()

    assert update["file"] == "release.md"
    assert update["problems"] == [
        f"The channel {need}. An admin selects it on the Channels tab of the agent."
        for need in (
            "'phone' needs a number",
            "'whatsapp' needs a number",
            "'slack' needs a Slack channel",
        )
    ]


async def test_updates_lists_a_missing_parent_before_a_missing_number(manifests, druks_db, client):
    await Account.get_or_create(druks_db, ADMIN)
    (manifests / "desk.md").write_text(
        agent_file("front-desk", "Front desk", "parent: lead", "channels: {phone: {}}")
    )
    await load_agents(manifests, druks_db)

    [update] = (await client.get("/api/inbox/updates")).json()

    assert update["problems"] == [
        "No agent has the slug 'lead'. Correct parent, or remove it.",
        "The channel 'phone' needs a number. An admin selects it on the Channels tab of the agent.",
    ]


async def test_a_save_writes_the_new_channels_without_addresses(
    manifests, declared_services, druks_db, client, file_agent
):
    await load_records(manifests, druks_db, "desk_visits", GUEST_SHELVES)
    number = await link(druks_db, await bot_account(druks_db))
    agent = await druks_db.get(Agent, file_agent["id"])
    agent.channels.append(AgentChannel(source="slack", room_id="C1"))
    agent.channels.append(AgentChannel(source="whatsapp", connection_id=number.id))
    await druks_db.flush()
    channels = [
        {"source": "slack", "roomId": "C1", "instructions": "Answer in the thread."},
        {"source": "whatsapp", "connectionId": number.id, "guestApps": ["desk_visits"]},
        {"source": "call"},
    ]

    response = await client.patch(f"/api/agents/{agent.id}", json={"channels": channels})

    assert response.is_success
    keys = yaml.safe_load((await read_installed())["release.md"].partition("\n---\n")[0])
    assert keys["channels"] == {
        "slack": {"instructions": "Answer in the thread."},
        "whatsapp": {"apps": ["desk_visits"]},
        "phone": {},
    }


async def test_a_save_keeps_an_unavailable_guest_app_in_the_file(
    manifests, druks_db, client, file_agent
):
    agent = await druks_db.get(Agent, file_agent["id"])
    agent.channels.append(AgentChannel(source="whatsapp", guest_apps=["missing"]))
    await druks_db.flush()

    response = await client.patch(f"/api/agents/{agent.id}", json={"description": "Ships."})

    assert response.is_success
    keys = yaml.safe_load((await read_installed())["release.md"].partition("\n---\n")[0])
    assert keys["channels"] == {"whatsapp": {"apps": ["missing"]}}


async def test_files_load_before_the_first_account_and_sign_in_does_not_reload_them(
    manifests, druks_db, client
):
    server = await McpServer.create(
        druks_db, name="builds", url="https://builds.example.com/mcp", is_oauth=True
    )
    # Each person signs in to this server, so Druks cannot read it for no account.
    server.identity_mode = IdentityMode.PER_USER
    for number in range(5):
        (manifests / f"child-{number}.md").write_text(
            agent_file(f"child-{number}", f"Child {number}", "parent: release-manager")
        )
    (manifests / "release.md").write_text(
        agent_file("release-manager", "Release manager", "services: [builds]")
    )
    await load_agents(manifests, druks_db)
    assert len(await Agent.list_public(druks_db)) == 6
    assert not await Agent.list_files_to_fix(druks_db)
    (manifests / "release.md").write_text(RELEASE)
    await install_manifests(manifests)

    agents = (await client.get("/api/agents")).json()

    settings = await InstallationSettings.get_or_create(druks_db)
    [parent] = [agent for agent in agents if not agent["parentId"]]
    assert parent["slug"] == "release-manager"
    assert parent["services"] == ["builds"]
    assert [agent["parentId"] for agent in agents if agent["parentId"]] == [parent["id"]] * 5
    assert all(
        agent["ownerId"] is None
        and agent["owner"] is None
        and not agent["isPrivate"]
        and agent["harness"] == settings.default_harness
        and agent["model"] == settings.default_model
        for agent in agents
    )


async def test_a_workflow_finds_the_agent_of_a_file_by_slug(manifests, file_agent, direct_steps):
    (manifests / "ship-release.yaml").write_text("""\
apiVersion: druks/v1
kind: Workflow
name: ship-release
agent: release-manager
runs: {onDemand: true}
steps:
  - {name: ship, run: "true"}
""")
    loader.load_installed_apps()
    workflow = get_workflow("ship-release")
    find_agent = vars(workflow)["run.agent"]
    assert await find_agent(workflow(), {}) == file_agent["id"]


async def test_a_file_changes_the_public_agent_that_has_its_slug(manifests, druks_db):
    await Account.get_or_create(druks_db, ADMIN)
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    settings = await InstallationSettings.get_or_create(druks_db)
    await SkillCollection.create(
        druks_db,
        source="https://github.com/o/r",
        name="o/r",
        skills=[InstalledSkill(name="notes", description="one", path="/p/notes", content_hash="a")],
    )
    agent = Agent(
        owner_id=owner.id,
        slug="release-manager",
        name="Release manager",
        description="Reviews releases.",
        instructions="Write the notes.",
        skills=[],
        services=[],
        harness=settings.default_harness,
        model="custom/model",
        is_private=False,
        channels=[AgentChannel(source="slack", room_id="C1")],
    )
    druks_db.add(agent)
    await druks_db.flush()
    (manifests / "release.md").write_text(
        agent_file("release-manager", "Shipper", "skills: [notes, notes]")
    )
    await load_agents(manifests, druks_db)

    loaded_agent = await Agent.get_for_slug(druks_db, "release-manager")
    assert loaded_agent.id == agent.id
    assert (loaded_agent.name, loaded_agent.instructions) == ("Shipper", "Check the build.")
    assert loaded_agent.skills == ["notes"]
    assert (loaded_agent.owner_id, loaded_agent.model, loaded_agent.channels[0].room_id) == (
        owner.id,
        "custom/model",
        "C1",
    )


async def test_refused_files_keep_the_last_text_and_give_the_admin_the_reasons(
    manifests, druks_db, client, file_agent
):
    private_agent = (await client.post("/api/agents", json={**AGENT, "isPrivate": True})).json()
    path = manifests / "release.md"
    old_hash = hashlib.sha256(path.read_bytes()).hexdigest()
    path.write_text(RELEASE.replace("label:", "extra: true\nlabel:").replace("Check", "Skip"))
    (manifests / "private.md").write_text(agent_file(private_agent["slug"], "Other"))
    (manifests / "name.md").write_text(agent_file("other", "Release manager"))
    (manifests / "skill.md").write_text(agent_file("writer", "Writer", "skills: [missing]"))
    (manifests / "service.md").write_text(agent_file("reader", "Reader", "services: [missing]"))
    for file in ("a.md", "b.md"):
        (manifests / file).write_text(agent_file("copy", "Copy"))
    (manifests / "child.md").write_text(agent_file("child", "Child", "parent: unknown"))
    (manifests / "notes.md").write_text("---\nkind: Notes\n---\nNotes.")
    await load_agents(manifests, druks_db)

    agent = await druks_db.get(Agent, file_agent["id"])
    assert (agent.instructions, agent.file_name, agent.file_hash) == (
        "Check the build.",
        path.name,
        old_hash,
    )
    child = await Agent.get_for_slug(druks_db, "child")
    assert child.parent_id is None
    problems = await list_problems(client)
    assert set(problems) == {
        "release.md",
        "private.md",
        "name.md",
        "skill.md",
        "service.md",
        "a.md",
        "b.md",
        "child.md",
    }
    assert "extra" in problems["release.md"]
    assert "owner only" in problems["private.md"]
    assert "already exists" in problems["name.md"]
    assert "not enabled" in problems["skill.md"]
    assert "cannot list" in problems["service.md"]
    assert "'copy': a.md, b.md" in problems["a.md"]
    assert problems["a.md"] == problems["b.md"]
    assert "unknown" in problems["child.md"]


async def test_a_file_that_druks_cannot_read_keeps_its_agent_and_gives_a_reason(
    manifests, druks_db, client, file_agent
):
    (manifests / "release.md").write_bytes(b"\xef\xbb\xbf" + RELEASE.encode())
    (manifests / "date.md").write_text(agent_file("dated", "2026-13-01"))
    await load_agents(manifests, druks_db)

    agent = await druks_db.get(Agent, file_agent["id"])
    assert agent.file_name == "release.md"
    problems = await list_problems(client)
    assert set(problems) == {"release.md", "date.md"}
    assert "with a line of three hyphens" in problems["release.md"]


async def test_a_file_that_names_another_agent_frees_the_first_agent(
    manifests, druks_db, client, file_agent
):
    path = manifests / "release.md"
    path.write_text(agent_file("ship-manager", "Release manager"))
    await load_agents(manifests, druks_db)

    agent = await druks_db.get(Agent, file_agent["id"])
    assert agent.file_name is None
    assert "already exists" in (await list_problems(client))["release.md"]
    await client.delete(f"/api/agents/{file_agent['id']}")
    assert list(await read_installed()) == ["release.md"]


async def test_inbox_lists_a_valid_file_that_druks_has_not_loaded(manifests, client, file_agent):
    (manifests / "release.md").write_text(RELEASE.replace("Check", "Skip"))
    (manifests / "writer.md").write_text(agent_file("writer", "Writer"))
    await install_manifests(manifests)
    problems = await list_problems(client)
    assert set(problems) == {"release.md", "writer.md"}
    assert all("has not loaded this file" in problem for problem in problems.values())


async def test_a_save_writes_the_file_and_the_same_agent_survives_a_restart(
    druks_db, client, file_agent
):
    url = f"/api/agents/{file_agent['id']}"
    response = await client.patch(url, json={"instructions": "Check the tag.", "effort": "max"})
    assert response.json()["fileName"] == "release.md"
    edited = RELEASE.replace("Check the build.", "Check the tag.")
    assert await read_installed() == {"release.md": edited}
    # The save kept the digest of the text that it wrote, so the next save finds its file.
    response = await client.patch(url, json={"instructions": "Check the notes."})
    assert response.json()["instructions"] == "Check the notes."
    await Agent.load_files(druks_db)
    agent = await druks_db.get(Agent, file_agent["id"])
    assert agent.instructions == "Check the notes."
    assert agent.effort == "max"
    text = (await read_installed())["release.md"]
    assert agent.file_hash == hashlib.sha256(text.encode()).hexdigest()


async def test_a_save_keeps_a_parent_that_no_agent_has(manifests, druks_db, client):
    (manifests / "child.md").write_text(agent_file("child", "Child", "parent: lead"))
    await Account.get_or_create(druks_db, ADMIN)
    await load_agents(manifests, druks_db)
    [child] = (await client.get("/api/agents")).json()
    await client.patch(f"/api/agents/{child['id']}", json={"description": "Ships."})
    text = (await read_installed())["child.md"]
    assert "description: Ships.\n" in text
    assert "parent: lead\n" in text


async def test_a_new_agent_under_the_agent_of_a_file_leaves_the_file(manifests, client, file_agent):
    # A save of the agent would refuse this text, so the answer shows that Druks wrote none.
    (manifests / "release.md").write_text(RELEASE + "\n")
    await install_manifests(manifests)
    response = await client.post("/api/agents", json={**AGENT, "parentId": file_agent["id"]})
    assert response.status_code == 201
    assert await read_installed() == {"release.md": RELEASE + "\n"}


@pytest.mark.parametrize("removed", [False, True])
async def test_a_save_refuses_a_file_that_changed_after_the_load(
    manifests, client, file_agent, removed
):
    path = manifests / "release.md"
    if removed:
        path.unlink()
    else:
        path.write_text(RELEASE + "\n")
    await install_manifests(manifests)
    response = await client.patch(
        f"/api/agents/{file_agent['id']}", json={"instructions": "Skip the build."}
    )
    assert response.status_code == 422
    assert response.json()["detail"] == (
        "The file release.md changed on the server. Druks loads it at its next start. "
        "Then make your change again."
    )
    assert await read_installed() == ({} if removed else {"release.md": RELEASE + "\n"})


async def test_an_agent_of_a_file_cannot_be_private(client, file_agent):
    response = await client.patch(f"/api/agents/{file_agent['id']}", json={"isPrivate": True})
    assert response.status_code == 422
    assert "Everyone" in response.json()["detail"]


async def test_delete_removes_the_file_and_keeps_the_deleted_agent(druks_db, client, file_agent):
    response = await client.delete(f"/api/agents/{file_agent['id']}")
    assert response.status_code == 204
    assert not await read_installed()
    await Agent.load_files(druks_db)
    assert not await Agent.get_for_slug(druks_db, file_agent["slug"])
    deleted_agent = await druks_db.get(Agent, file_agent["id"], populate_existing=True)
    assert deleted_agent.deleted_at
    assert deleted_agent.instructions == file_agent["instructions"]


async def test_removing_the_file_frees_the_agent_at_the_next_start(
    manifests, druks_db, client, file_agent
):
    (manifests / "release.md").unlink()
    await load_agents(manifests, druks_db)
    admin = await Account.get_default(druks_db)
    response = await client.patch(
        f"/api/agents/{file_agent['id']}",
        json={"isPrivate": True, "ownerId": admin.id},
    )
    assert response.json()["fileName"] is None
    assert response.json()["isPrivate"]
    assert not await read_installed()


async def test_a_save_on_the_page_ends_a_circle_of_parents_that_the_files_give(
    client, circle_agents
):
    a_id = circle_agents["a"]["id"]
    page_agent = await client.post("/api/agents", json={**AGENT, "parentId": a_id})
    assert page_agent.status_code == 201

    response = await client.patch(
        f"/api/agents/{circle_agents['b']['id']}", json={"parentId": a_id}
    )

    assert response.json()["parentId"] == a_id
    installed = await read_installed()
    assert "parent: a\n" in installed["b.md"]
    assert "parent:" not in installed["a.md"]


async def test_a_refused_save_writes_no_file(client, circle_agents):
    await client.post("/api/agents", json=AGENT)
    texts = await read_installed()

    response = await client.patch(
        f"/api/agents/{circle_agents['b']['id']}",
        json={"parentId": circle_agents["a"]["id"], "name": AGENT["name"]},
    )

    assert response.status_code == 422
    assert await read_installed() == texts
