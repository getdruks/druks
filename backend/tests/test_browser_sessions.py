import base64

import pytest
from conftest import IDENTITY_HEADER, header_client
from druks import database
from druks.accounts.dependencies import current_account, current_session_account
from druks.accounts.models import Account, PersonalAccessToken
from druks.apps import App
from druks.browser import routes
from druks.browser.enums import BrowserSessionPayloadFormat, BrowserSessionStatus
from druks.browser.models import BrowserPermission, StoredBrowserSession
from druks.browser.sessions import BrowserSession
from druks.db import db_session
from druks.testing import configure_app_for_test, make_settings
from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy_encrypted_field import SecretDecryptError
from sqlalchemy_encrypted_field import utils as secret_utils


@pytest.fixture
def notebook(declared_apps):
    class Notebook(App):
        name = "notebook"
        archive = BrowserSession(site="archive.example")
        journal = BrowserSession(site="journal.example")
        weather = BrowserSession(site="weather.example", anonymous=True)

    return Notebook


@pytest.fixture
async def admin(druks_db):
    """The first account, so an admin. The client of a test signs in as it."""
    return await Account.get_or_create(druks_db, "op@example.com")


@pytest.fixture
async def member(admin):
    return await Account.get_or_create(admin.session, "member@example.com")


@pytest.fixture
def client(tmp_path, admin, monkeypatch):
    settings = make_settings(tmp_path)
    app = configure_app_for_test(settings=settings)
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        for dependency in (current_account, current_session_account):
            app.dependency_overrides.pop(dependency, None)


@pytest.fixture
def people(tmp_path, admin):
    """A client that signs in as the person whose username a request names."""
    with header_client(tmp_path) as people_client:
        yield people_client


def as_person(account: Account) -> dict[str, str]:
    return {IDENTITY_HEADER: account.username, "origin": "http://testserver"}


class FakeLoginWindow:
    opened: list[str] = []
    closed: list[str] = []

    @classmethod
    async def open(cls, profile) -> None:
        cls.opened.append(profile.id)

    @classmethod
    async def close_for(cls, profile_id) -> None:
        cls.closed.append(profile_id)


@pytest.fixture
def login_window(monkeypatch):
    monkeypatch.setattr(routes, "LoginWindow", FakeLoginWindow)
    monkeypatch.setattr(FakeLoginWindow, "opened", [])
    monkeypatch.setattr(FakeLoginWindow, "closed", [])
    return FakeLoginWindow


async def make_profile(account: Account, site: str, *, is_shared: bool = False):
    return await StoredBrowserSession.create(
        db_session(), account=account, site=site, is_shared=is_shared, is_read_only=True
    )


async def test_sites_that_apps_state_list_without_a_row_and_the_read_writes_nothing(
    client, notebook
):
    listed = {entry["site"]: entry for entry in client.get("/api/browser-sessions").json()}

    entry = listed["archive.example"]
    assert entry["id"] is None
    assert entry["status"] == BrowserSessionStatus.NEEDS_LOGIN
    assert entry["apps"] == ["notebook"]
    assert entry["createdAt"] is None
    assert listed["weather.example"]["status"] == BrowserSessionStatus.ANONYMOUS
    assert not await db_session().scalar(select(StoredBrowserSession.id))


async def test_list_holds_own_and_shared_profiles_and_no_private_profile_of_another(
    client, notebook, admin, member
):
    """An admin sees the shared profile of a member, never a private one."""
    own = await make_profile(admin, "archive.example")
    shared = await make_profile(member, "www.journal.example", is_shared=True)
    await make_profile(member, "private.example")

    listed = client.get("/api/browser-sessions").json()

    profiles = {entry["id"]: entry for entry in listed if entry["id"]}
    assert set(profiles) == {own.id, shared.id}
    assert profiles[own.id]["isOwn"] is True
    assert profiles[own.id]["apps"] == ["notebook"]
    assert profiles[shared.id]["owner"] == "member@example.com"
    assert profiles[shared.id]["isOwn"] is False
    # The shared profile is for a subdomain, so it does not serve journal.example.
    assert [
        entry["site"] for entry in listed if not entry["id"] and entry["apps"] == ["notebook"]
    ] == [
        "journal.example",
        "weather.example",
    ]


async def test_create_writes_a_profile_that_needs_a_login(client, admin):
    created = client.post("/api/browser-sessions", json={"site": "Atlas.Example"})

    assert created.status_code == 201
    assert created.json()["site"] == "atlas.example"
    assert created.json()["status"] == BrowserSessionStatus.NEEDS_LOGIN
    assert created.json()["isShared"] is False
    assert created.json()["isReadOnly"] is True
    again = client.post("/api/browser-sessions", json={"site": "atlas.example"})
    assert again.status_code == 409


async def test_create_refuses_a_site_that_is_not_a_bare_host(client, admin):
    refused = client.post("/api/browser-sessions", json={"site": "https://atlas.example/feed"})

    assert refused.status_code == 422
    assert "for example atlas.example" in refused.json()["detail"]
    too_long = client.post("/api/browser-sessions", json={"site": "a" * 252 + ".com"})
    assert too_long.status_code == 422


async def test_one_shared_profile_for_each_site(client, admin, member):
    await make_profile(member, "atlas.example", is_shared=True)
    own = await make_profile(admin, "atlas.example")

    created = client.post("/api/browser-sessions", json={"site": "pad.example", "isShared": True})
    assert created.status_code == 201
    refused = client.patch(
        f"/api/browser-sessions/{own.id}", json={"isShared": True, "isReadOnly": True}
    )

    assert refused.status_code == 409
    assert "member@example.com shares" in refused.json()["detail"]


async def test_another_persons_profile_is_hidden_when_private_and_refused_when_shared(
    people, admin, member, login_window
):
    hidden = await make_profile(member, "private.example")
    shared = await make_profile(member, "shared.example", is_shared=True)
    switches = {"isShared": False, "isReadOnly": True}

    for profile, status in ((hidden, 404), (shared, 403)):
        base = f"/api/browser-sessions/{profile.id}"
        answers = [
            people.patch(base, json=switches, headers=as_person(admin)),
            people.delete(base, headers=as_person(admin)),
            people.put(
                f"{base}/state?payloadFormat=storage_state", content=b"x", headers=as_person(admin)
            ),
            people.post(f"{base}/login-window", headers=as_person(admin)),
            people.post(f"{base}/login-window/save", headers=as_person(admin)),
            people.post(f"{base}/login-window/cancel", headers=as_person(admin)),
        ]
        assert [answer.status_code for answer in answers] == [status] * 6
        with (
            pytest.raises(WebSocketDisconnect) as refused,
            people.websocket_connect(f"{base}/login-window/ws", headers=as_person(admin)),
        ):
            pass
        assert refused.value.code == 1008
    assert login_window.opened == []


async def test_a_member_makes_a_profile_signs_in_and_turns_its_switches(
    people, member, login_window
):
    created = people.post(
        "/api/browser-sessions", json={"site": "atlas.example"}, headers=as_person(member)
    )
    assert created.status_code == 201
    base = f"/api/browser-sessions/{created.json()['id']}"

    imported = people.put(
        f"{base}/state?payloadFormat=storage_state", content=b"{}", headers=as_person(member)
    )
    assert imported.status_code == 204
    assert people.post(f"{base}/login-window", headers=as_person(member)).status_code == 204
    assert login_window.opened == [created.json()["id"]]

    switched = people.patch(
        base, json={"isShared": True, "isReadOnly": False}, headers=as_person(member)
    )
    assert switched.status_code == 200
    assert switched.json()["isShared"] is True
    assert switched.json()["isReadOnly"] is False
    assert people.delete(base, headers=as_person(member)).status_code == 204
    profile = await db_session().get(StoredBrowserSession, created.json()["id"])
    assert profile.deleted_at


async def test_opening_the_login_window_opens_the_owners_profile(client, admin, login_window):
    profile = await make_profile(admin, "archive.example")

    opened = client.post(f"/api/browser-sessions/{profile.id}/login-window")

    assert opened.status_code == 204
    assert login_window.opened == [profile.id]


async def test_delete_drops_the_login_keeps_the_row_and_closes_the_window(
    client, admin, login_window
):
    profile = await make_profile(admin, "archive.example")
    await profile.store_payload(b"login", payload_format=BrowserSessionPayloadFormat.PROFILE_DIR)
    await BrowserPermission.allow(db_session(), account=admin, profile_id=profile.id, agent_id=None)

    assert client.delete(f"/api/browser-sessions/{profile.id}").status_code == 204

    db_session().expunge_all()
    deleted = await db_session().get(StoredBrowserSession, profile.id)
    assert deleted.deleted_at
    assert not deleted.payload
    assert login_window.closed == [profile.id]
    assert not await BrowserPermission.exists(
        db_session(), account=admin, profile_id=profile.id, agent_id=None
    )
    assert client.post("/api/browser-sessions", json={"site": "archive.example"}).status_code == 201


async def test_import_stores_the_login_encrypted_and_it_survives_restart(
    client, admin, tmp_path, monkeypatch
):
    profile = await make_profile(admin, "archive.example")
    payload = b'{"cookies":[{"name":"auth_token","value":"secret"}],"origins":[]}'
    uploaded = client.put(
        f"/api/browser-sessions/{profile.id}/state?payloadFormat=storage_state",
        content=payload,
        headers={"Content-Type": "application/octet-stream"},
    )
    assert uploaded.status_code == 204
    [listed] = [entry for entry in client.get("/api/browser-sessions").json() if entry["id"]]
    assert listed["status"] == BrowserSessionStatus.READY
    assert listed["payloadFormat"] == BrowserSessionPayloadFormat.STORAGE_STATE
    assert listed["lastRefreshedAt"]

    stored = (
        await db_session().execute(
            text("SELECT payload FROM browser_sessions WHERE id = :id"),
            {"id": profile.id},
        )
    ).scalar_one()
    assert payload not in bytes(stored)
    with pytest.raises(SecretDecryptError):
        secret_utils.decrypt(bytes(stored), "another_table.payload")

    wrong_key = base64.b64encode(b"1" * 32).decode()
    wrong_settings = make_settings(tmp_path / "wrong", secrets_key=wrong_key)
    db_session().expunge_all()
    restarted = await db_session().get(StoredBrowserSession, profile.id)
    with monkeypatch.context() as patch:
        # The plane reads its keys through druks.database at each use.
        patch.setattr(database, "get_settings", lambda: wrong_settings)
        with pytest.raises(SecretDecryptError):
            restarted.payload.decrypt()
    assert restarted.payload.decrypt() == payload


async def test_upload_rejects_payloads_above_the_cap(client, admin, monkeypatch):
    profile = await make_profile(admin, "archive.example")
    monkeypatch.setattr(routes, "MAX_PAYLOAD_BYTES", 3)

    response = client.put(
        f"/api/browser-sessions/{profile.id}/state?payloadFormat=storage_state", content=b"four"
    )

    assert response.status_code == 413
    assert "256 MB" in response.json()["detail"]
    await db_session().refresh(profile)
    assert profile.status == BrowserSessionStatus.NEEDS_LOGIN.value


async def test_upload_warns_at_the_product_threshold(client, admin, monkeypatch, caplog):
    profile = await make_profile(admin, "archive.example")
    monkeypatch.setattr(routes, "PAYLOAD_WARNING_BYTES", 3)

    with caplog.at_level("WARNING"):
        response = client.put(
            f"/api/browser-sessions/{profile.id}/state?payloadFormat=storage_state",
            content=b"three",
        )

    assert response.status_code == 204
    assert "received a 5-byte payload" in caplog.text


async def test_bearer_pat_reads_profiles_but_cannot_change_them(tmp_path, admin):
    settings = make_settings(
        tmp_path,
        identity={"mode": "header", "header": "X-Edge-Email"},
    )
    profile = await make_profile(admin, "archive.example")
    _, token = await PersonalAccessToken.create(admin.session, account_id=admin.id, name="agent")
    await db_session().commit()
    headers = {"Authorization": f"Bearer {token}"}
    base = f"/api/browser-sessions/{profile.id}"

    with TestClient(configure_app_for_test(settings=settings, authenticated=False)) as pat_client:
        assert pat_client.get("/api/browser-sessions", headers=headers).status_code == 200
        changes = (
            pat_client.post("/api/browser-sessions", json={"site": "pad.example"}, headers=headers),
            pat_client.patch(base, json={"isShared": True, "isReadOnly": True}, headers=headers),
            pat_client.put(
                f"{base}/state?payloadFormat=storage_state", content=b"blocked", headers=headers
            ),
            pat_client.post(f"{base}/login-window", headers=headers),
            pat_client.delete(base, headers=headers),
        )

    assert [response.status_code for response in changes] == [401] * 5
