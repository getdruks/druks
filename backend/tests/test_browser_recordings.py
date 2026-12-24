from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from conftest import IDENTITY_HEADER, header_app
from druks.accounts.models import Account
from druks.browser.agent_browsers import AgentBrowser
from druks.browser.models import BrowserEntry, BrowserProfile, BrowserRecording
from druks.browser.recording_routes import recording_socket
from druks.chat.models import Conversation
from druks.durable.models import Run
from druks.files import File
from druks.files.models import FileRecord
from druks.models import Base
from druks.testing import asgi_client, seed_call, seed_run
from fastapi import WebSocket
from sqlalchemy import delete, select


@pytest.fixture
async def client(druks_db, tmp_path):
    async with asgi_client(header_app(tmp_path)) as client:
        yield client


@pytest.fixture
async def owner(druks_db):
    await Account.get_or_create(druks_db, "admin@example.com")
    return await Account.get_or_create(druks_db, "owner@example.com")


async def make_recording(
    session, owner, *, kind="private", conversation=None, site="atlas.example"
):
    profile = None
    if kind != "anonymous":
        account = owner if kind == "private" else None
        profile = await BrowserProfile.create(
            session, account=account, site="atlas.example", is_read_only=True
        )
    call_id = None
    if not conversation:
        run = await seed_run(session, kind="chat.run_task", account_id=owner.id)
        call_id = (await seed_call(session, run, "read")).id
    recording = BrowserRecording(
        browser_key="agent_browser:test",
        profile_id=profile and profile.id,
        site=site,
        conversation_id=conversation and conversation.id,
        agent_call_id=call_id,
        started_at=Base.utc_now() - timedelta(seconds=40),
        last_step_at=Base.utc_now(),
    )
    session.add(recording)
    await session.flush()
    screenshot = await File.create(
        name="page.jpg", content=b"jpeg", content_type="image/jpeg", app="core", uploaded_by=None
    )
    screen_recording = await File.create(
        name="page.mp4", content=b"mp4", content_type="video/mp4", app="core", uploaded_by=None
    )
    session.add_all(
        [
            BrowserEntry(
                recording_id=recording.id,
                started_at=recording.started_at,
                screenshot=screenshot,
                screen_recording=screen_recording,
            ),
            BrowserEntry(
                recording_id=recording.id, started_at=recording.last_step_at, step="Scrolled"
            ),
        ]
    )
    await session.commit()
    return recording, screenshot


@pytest.mark.parametrize("kind", ["private", "shared", "anonymous"])
@pytest.mark.parametrize("person", ["owner", "other", "admin"])
async def test_run_recording_and_screenshot_access(druks_db, owner, client, kind, person):
    recording, screenshot = await make_recording(druks_db, owner, kind=kind)
    headers = {IDENTITY_HEADER: f"{person}@example.com"}
    path = f"/api/browsers/recordings/{recording.id}"
    listed = await client.get("/api/browsers/recordings", headers=headers)
    detail = await client.get(path, headers=headers)
    image = await client.get(screenshot.url, headers=headers)
    screen_recording_id = await druks_db.scalar(
        select(FileRecord.id).where(FileRecord.name == "page.mp4")
    )
    screen_recording = await client.get(f"/api/files/{screen_recording_id}", headers=headers)

    is_visible = kind != "private" or person == "owner"
    if is_visible:
        [item] = listed.json()
        assert item["screenshot"]["url"] == screenshot.url
        assert item["duration"] == detail.json()["entries"][-1]["elapsed"] == 3
        assert (image.content, screen_recording.content) == (b"jpeg", b"mp4")
    else:
        assert listed.json() == []
        assert detail.status_code == image.status_code == screen_recording.status_code == 404

    removed = await client.delete(path, headers=headers)
    if person == ("owner" if kind == "private" else "admin"):
        assert removed.status_code == 204
        assert (await client.get(screenshot.url, headers=headers)).status_code == 404
    else:
        assert removed.status_code == (403 if is_visible else 404)


async def test_a_recording_of_a_browser_with_no_site_lists_with_no_site(druks_db, owner, client):
    await make_recording(druks_db, owner, kind="anonymous", site=None)

    listed = await client.get(
        "/api/browsers/recordings", headers={IDENTITY_HEADER: "owner@example.com"}
    )

    [item] = listed.json()
    assert item["site"] is None


async def test_a_shared_profile_does_not_share_the_chat(druks_db, owner, client):
    chat = await Conversation.create(druks_db, account_id=owner.id, body="Read the page")
    recording, screenshot = await make_recording(druks_db, owner, kind="shared", conversation=chat)
    path = f"/api/browsers/recordings/{recording.id}"
    headers = {IDENTITY_HEADER: "admin@example.com"}
    assert (await client.get(path, headers=headers)).status_code == 404
    assert (await client.get(screenshot.url, headers=headers)).status_code == 404
    assert (await client.delete(path, headers={IDENTITY_HEADER: owner.username})).status_code == 204


async def test_deleted_chat_hides_its_screenshots_even_from_the_owner(druks_db, owner, client):
    chat = await Conversation.create(druks_db, account_id=owner.id, body="Read the page")
    recording, screenshot = await make_recording(druks_db, owner, conversation=chat)
    chat.deleted_at = Base.utc_now()
    await druks_db.commit()

    for path in (screenshot.url, f"/api/browsers/recordings/{recording.id}"):
        response = await client.get(path, headers={IDENTITY_HEADER: owner.username})
        assert response.status_code == 404


async def test_only_the_private_owner_keeps_access_after_run_deletion(druks_db, owner, client):
    private, screenshot = await make_recording(druks_db, owner)
    shared, _ = await make_recording(druks_db, owner, kind="shared")
    await druks_db.execute(delete(Run))
    await druks_db.commit()

    headers = {IDENTITY_HEADER: owner.username}
    listed = await client.get("/api/browsers/recordings", headers=headers)
    assert [row["id"] for row in listed.json()] == [private.id]
    assert (await client.get(screenshot.url, headers=headers)).status_code == 200
    await druks_db.refresh(shared)
    assert not shared.agent_call_id


async def test_seven_days_start_at_the_last_step(druks_db, owner, client):
    recording, screenshot = await make_recording(druks_db, owner)
    recording.started_at -= timedelta(days=8)
    recording.last_step_at -= timedelta(days=6)
    await BrowserRecording.reap(druks_db)
    assert await druks_db.scalar(select(BrowserRecording.id)) == recording.id

    recording.last_step_at -= timedelta(days=1)
    await BrowserRecording.reap(druks_db)
    assert not await druks_db.scalar(select(BrowserEntry.id))
    assert not await druks_db.scalar(select(BrowserRecording.id))
    assert not await druks_db.scalar(select(FileRecord.id).where(FileRecord.deleted_at.is_(None)))


@pytest.mark.parametrize("refusal", ["origin", "bearer", "other", "closed", "headless"])
async def test_live_socket_refuses_with_policy_code(druks_db, owner, tmp_path, refusal):
    app = header_app(tmp_path)
    recording, _ = await make_recording(druks_db, owner)
    if refusal != "closed":
        await AgentBrowser(
            recording.browser_key,
            "host",
            "token",
            site=recording.site,
            recording_id=recording.id,
            is_headless=refusal == "headless",
        ).save(60)
    headers = {
        "host": "testserver",
        "origin": "http://other.example" if refusal == "origin" else "http://testserver",
        IDENTITY_HEADER: "admin@example.com" if refusal == "other" else owner.username,
    }
    if refusal == "bearer":
        headers["authorization"] = "Bearer key"
    send = AsyncMock()
    socket = WebSocket(
        {
            "type": "websocket",
            "app": app,
            "headers": [(key.lower().encode(), value.encode()) for key, value in headers.items()],
        },
        AsyncMock(),
        send,
    )
    await recording_socket(socket, recording.id)
    assert send.await_args.args[0]["code"] == 1008
