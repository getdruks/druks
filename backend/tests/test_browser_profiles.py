import asyncio
import base64
import json

import pytest
from conftest import IDENTITY_HEADER, header_client
from druks import database
from druks.accounts.dependencies import current_account, current_session_account
from druks.accounts.models import Account, PersonalAccessToken
from druks.apps import App
from druks.browser import routes
from druks.browser.constants import LOGIN_WINDOW_KEY_PREFIX
from druks.browser.enums import BrowserSessionStatus
from druks.browser.models import BrowserPermission, BrowserProfile, BrowserState
from druks.browser.sessions import BrowserSession
from druks.chat.models import Conversation
from druks.db import db_session
from druks.models import Base
from druks.redis import get_client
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
        forms = BrowserSession()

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


async def make_profile(account: Account | None, site: str):
    """A profile of the account. With no account, the shared profile of the site."""
    return await BrowserProfile.create(db_session(), account=account, site=site, is_read_only=True)


async def test_sites_that_apps_state_list_without_a_row_and_the_read_writes_nothing(
    client, notebook
):
    listed = {entry["site"]: entry for entry in client.get("/api/browsers/profiles").json()}

    entry = listed["archive.example"]
    assert entry["id"] is None
    assert entry["status"] == BrowserSessionStatus.NEEDS_LOGIN
    assert entry["apps"] == ["notebook"]
    assert entry["createdAt"] is None
    # A session with no site has no line.
    assert None not in listed
    assert not await db_session().scalar(select(BrowserProfile.id))


async def test_list_holds_own_and_shared_profiles_and_no_profile_of_another(
    client, notebook, admin, member
):
    """A person sees their own profiles and the shared ones. An admin too sees no
    profile of another person."""
    own_profile = await make_profile(admin, "archive.example")
    shared_profile = await make_profile(None, "www.journal.example")
    await make_profile(member, "private.example")

    listed = client.get("/api/browsers/profiles").json()

    profiles = {entry["id"]: entry for entry in listed if entry["id"]}
    assert set(profiles) == {own_profile.id, shared_profile.id}
    assert (profiles[own_profile.id]["isOwn"], profiles[own_profile.id]["isShared"]) == (
        True,
        False,
    )
    assert profiles[own_profile.id]["apps"] == ["notebook"]
    assert (profiles[shared_profile.id]["isOwn"], profiles[shared_profile.id]["isShared"]) == (
        False,
        True,
    )
    # The shared profile is for a subdomain, so it does not serve journal.example.
    assert [
        entry["site"] for entry in listed if not entry["id"] and entry["apps"] == ["notebook"]
    ] == ["journal.example"]


async def test_create_writes_a_profile_that_needs_a_login(client, admin):
    created = client.post("/api/browsers/profiles", json={"site": "Atlas.Example"})

    assert created.status_code == 201
    assert created.json()["site"] == "atlas.example"
    assert created.json()["status"] == BrowserSessionStatus.NEEDS_LOGIN
    assert created.json()["isShared"] is False
    assert created.json()["isReadOnly"] is True
    again = client.post("/api/browsers/profiles", json={"site": "atlas.example"})
    assert again.status_code == 409


async def test_create_refuses_a_site_that_is_not_a_bare_host(client, admin):
    refused = client.post("/api/browsers/profiles", json={"site": "https://atlas.example/feed"})

    assert refused.status_code == 422
    assert "for example atlas.example" in refused.json()["detail"]
    too_long = client.post("/api/browsers/profiles", json={"site": "a" * 252 + ".com"})
    assert too_long.status_code == 422
    # A site also serves its subdomains, and an address of numbers has none.
    address = client.post("/api/browsers/profiles", json={"site": "10.0.0.5"})
    assert address.status_code == 422


async def test_only_an_admin_makes_the_one_shared_profile_of_a_site(people, admin, member):
    shared_body = {"site": "pad.example", "isShared": True}

    by_member = people.post("/api/browsers/profiles", json=shared_body, headers=as_person(member))
    created = people.post("/api/browsers/profiles", json=shared_body, headers=as_person(admin))
    again = people.post("/api/browsers/profiles", json=shared_body, headers=as_person(admin))
    created_own = people.post(
        "/api/browsers/profiles", json={"site": "pad.example"}, headers=as_person(member)
    )

    answers = [by_member, created, again, created_own]
    assert [answer.status_code for answer in answers] == [403, 201, 409, 201]
    assert (created.json()["isShared"], created.json()["isOwn"]) == (True, False)
    assert "has a shared browser profile for 'pad.example'" in again.json()["detail"]
    profile = await db_session().get(BrowserProfile, created.json()["id"])
    assert profile.account_id is None


async def test_another_persons_profile_is_hidden_and_a_shared_one_is_refused_to_a_member(
    people, admin, member, login_window
):
    hidden = await make_profile(admin, "private.example")
    shared_profile = await make_profile(None, "shared.example")

    for profile, status in ((hidden, 404), (shared_profile, 403)):
        base = f"/api/browsers/profiles/{profile.id}"
        answers = [
            people.patch(base, json={"isReadOnly": False}, headers=as_person(member)),
            people.delete(base, headers=as_person(member)),
            people.post(f"{base}/login-window", headers=as_person(member)),
            people.post(f"{base}/login-window/save", headers=as_person(member)),
            people.post(f"{base}/login-window/cancel", headers=as_person(member)),
        ]
        assert [answer.status_code for answer in answers] == [status] * 5
        with (
            people.websocket_connect(f"{base}/login-window/ws", headers=as_person(member)) as ws,
            pytest.raises(WebSocketDisconnect) as refused,
        ):
            ws.receive_text()
        assert (refused.value.code, refused.value.reason) == (
            1008,
            "Your account cannot open this browser profile.",
        )
    assert login_window.opened == []


async def test_the_sign_in_window_socket_says_why_it_closes(people, member, caplog):
    profile = await make_profile(member, "pad.example")
    elsewhere = {**as_person(member), "origin": "http://attacker.test"}

    reasons = []
    for headers in (elsewhere, as_person(member)):
        with (
            people.websocket_connect(
                f"/api/browsers/profiles/{profile.id}/login-window/ws", headers=headers
            ) as ws,
            pytest.raises(WebSocketDisconnect) as refused,
        ):
            ws.receive_text()
        reasons.append((refused.value.code, refused.value.reason))

    assert reasons == [
        (
            1008,
            "You opened Druks at an address that it does not expect. Open Druks at its own "
            "address, then reload.",
        ),
        (1008, "No sign-in window is open for this profile. Reload the page to open a new one."),
    ]
    assert (
        f"Refused the sign-in window socket of browser profile {profile.id} from origin "
        "http://attacker.test: You opened Druks at an address that it does not expect."
        in caplog.text
    )


async def stream_until_cancelled(websocket, host_id) -> None:
    await websocket.accept()
    await asyncio.Event().wait()


async def attach_until_cancelled(websocket, host_id) -> None:
    """A slow attach: the time runs out before the socket is accepted."""
    await asyncio.Event().wait()


@pytest.mark.parametrize("stream", [stream_until_cancelled, attach_until_cancelled])
async def test_the_sign_in_window_socket_closes_when_the_window_waited_too_long(
    people, member, caplog, monkeypatch, stream
):
    profile = await make_profile(member, "pad.example")
    await get_client().set(
        f"{LOGIN_WINDOW_KEY_PREFIX}{profile.id}", json.dumps({"host_id": "box-1"}), ex=1
    )
    monkeypatch.setattr(routes, "stream_screen", stream)

    with (
        people.websocket_connect(
            f"/api/browsers/profiles/{profile.id}/login-window/ws", headers=as_person(member)
        ) as ws,
        pytest.raises(WebSocketDisconnect) as closed,
    ):
        ws.receive_text()

    reason = (
        "This sign-in window waited too long, and Druks closed it. Reload the page to open a "
        "new one."
    )
    assert (closed.value.code, closed.value.reason) == (1008, reason)
    assert (
        f"Closed the sign-in window socket of browser profile {profile.id}: {reason}" in caplog.text
    )


async def test_an_admin_keeps_the_shared_profile_and_no_profile_of_another(
    people, admin, member, login_window
):
    shared_profile = await make_profile(None, "shared.example")
    hidden = await make_profile(member, "private.example")
    base = f"/api/browsers/profiles/{shared_profile.id}"

    switched = people.patch(base, json={"isReadOnly": False}, headers=as_person(admin))
    opened = people.post(f"{base}/login-window", headers=as_person(admin))
    deleted = people.delete(base, headers=as_person(admin))
    of_another = people.delete(f"/api/browsers/profiles/{hidden.id}", headers=as_person(admin))

    answers = [switched, opened, deleted, of_another]
    assert [answer.status_code for answer in answers] == [200, 204, 204, 404]
    assert switched.json()["isReadOnly"] is False
    assert login_window.opened == [shared_profile.id]


async def test_a_member_makes_a_profile_signs_in_and_turns_read_only_off(
    people, member, login_window
):
    created = people.post(
        "/api/browsers/profiles", json={"site": "atlas.example"}, headers=as_person(member)
    )
    assert created.status_code == 201
    base = f"/api/browsers/profiles/{created.json()['id']}"

    assert people.post(f"{base}/login-window", headers=as_person(member)).status_code == 204
    assert login_window.opened == [created.json()["id"]]

    switched = people.patch(base, json={"isReadOnly": False}, headers=as_person(member))
    assert switched.status_code == 200
    assert switched.json()["isReadOnly"] is False
    assert people.delete(base, headers=as_person(member)).status_code == 204
    profile = await db_session().get(BrowserProfile, created.json()["id"])
    assert profile.deleted_at


async def test_opening_the_login_window_opens_the_owners_profile(client, admin, login_window):
    profile = await make_profile(admin, "archive.example")

    opened = client.post(f"/api/browsers/profiles/{profile.id}/login-window")

    assert opened.status_code == 204
    assert login_window.opened == [profile.id]


async def test_delete_drops_the_login_keeps_the_row_and_closes_the_window(
    client, admin, login_window
):
    profile = await make_profile(admin, "archive.example")
    cookie = {"name": "session", "value": "login", "domain": "archive.example"}
    await profile.save_login(json.dumps({"cookies": [cookie], "origins": []}).encode())
    conversation = await Conversation.create(db_session(), account_id=admin.id, body="Read it")
    await BrowserPermission.allow(
        db_session(), conversation_id=conversation.id, profile_id=profile.id
    )

    assert client.delete(f"/api/browsers/profiles/{profile.id}").status_code == 204

    db_session().expunge_all()
    deleted = await db_session().get(BrowserProfile, profile.id)
    assert deleted.deleted_at
    state = await BrowserState.read(db_session(), [deleted], is_sign_in=True)
    assert not json.loads(state)["cookies"]
    assert login_window.closed == [profile.id]
    assert not await BrowserPermission.exists(
        db_session(), conversation_id=conversation.id, profile_id=profile.id
    )
    assert (
        client.post("/api/browsers/profiles", json={"site": "archive.example"}).status_code == 201
    )


def make_state(cookies) -> bytes:
    """The storage state of a browser that holds ``cookies``, each as its domain and its
    value."""
    cookies = [
        {"name": "session", "value": value, "domain": domain, "path": "/"}
        for domain, value in cookies
    ]
    return json.dumps({"cookies": cookies, "origins": []}).encode()


async def read_values(profile, *, is_sign_in=False) -> list[str]:
    state = await BrowserState.read(db_session(), [profile], is_sign_in=is_sign_in)
    return sorted(cookie["value"] for cookie in json.loads(state)["cookies"])


async def test_a_profile_keeps_the_state_of_its_site_and_only_a_sign_in_keeps_the_rest(admin):
    atlas = await make_profile(admin, "atlas.example")
    journal = await make_profile(admin, "journal.example")
    shared_profile = await make_profile(None, "atlas.example")
    # Each sign-in went through one sign-in service.
    await atlas.save_login(make_state([(".atlas.example", "a"), ("id.example", "id-a")]))
    await journal.save_login(make_state([("journal.example", "j"), ("id.example", "id-j")]))
    await shared_profile.save_login(make_state([("atlas.example", "s"), ("id.example", "id-s")]))

    # The browser of an agent gets the state of the sites of its profiles only.
    assert await read_values(atlas) == ["a"]
    assert await read_values(shared_profile) == ["s"]
    # The sign-in window gets the whole state of its owner.
    assert await read_values(atlas, is_sign_in=True) == ["a", "id-j", "j"]

    # The save of a step keeps the state of the site of its profile only.
    state = [("www.atlas.example", "a2"), ("id.example", "other"), ("journal.example", "x")]
    await atlas.update_login(make_state(state), loaded_at=Base.utc_now())

    assert await read_values(atlas, is_sign_in=True) == ["a2", "id-j", "j"]
    assert await read_values(shared_profile, is_sign_in=True) == ["id-s", "s"]

    # A page of a site also gets the cookies of a parent domain of the site, but not
    # the cookies that only the host of that domain gets.
    hub = await make_profile(admin, "app.hub.example")
    state = [(".hub.example", "h"), ("hub.example", "host"), ("login.hub.example", "l")]
    await hub.save_login(make_state(state))

    assert await read_values(hub) == ["h"]


async def test_the_save_of_a_step_keeps_the_cookie_of_a_newer_sign_in(admin):
    docs = await make_profile(admin, "docs.hub.example")
    mail = await make_profile(admin, "mail.hub.example")
    await docs.save_login(make_state([(".hub.example", "old"), ("docs.hub.example", "d")]))
    # The browser of a step loads the login. Then the person signs in to the other
    # profile, which uses the same cookie of the parent domain.
    loaded_at = Base.utc_now()
    await mail.save_login(make_state([(".hub.example", "new"), ("mail.hub.example", "m")]))

    state = [(".hub.example", "old"), ("docs.hub.example", "d2")]
    await docs.update_login(make_state(state), loaded_at=loaded_at)

    assert await read_values(docs) == ["d2", "new"]
    assert await read_values(mail) == ["m", "new"]


async def test_a_login_is_stored_encrypted_and_it_survives_restart(
    client, admin, tmp_path, monkeypatch
):
    profile = await make_profile(admin, "archive.example")
    storage_state = (
        b'{"cookies":[{"name":"auth_token","value":"secret","domain":"archive.example",'
        b'"path":"/"}],"origins":[]}'
    )
    await profile.save_login(storage_state)
    [listed] = [entry for entry in client.get("/api/browsers/profiles").json() if entry["id"]]
    assert listed["status"] == BrowserSessionStatus.READY
    assert listed["lastRefreshedAt"]

    query = text("SELECT storage_state FROM browser_states")
    stored = (await db_session().execute(query)).scalar_one()
    assert storage_state not in bytes(stored)
    with pytest.raises(SecretDecryptError):
        secret_utils.decrypt(bytes(stored), "another_table.storage_state")

    wrong_key = base64.b64encode(b"1" * 32).decode()
    wrong_settings = make_settings(tmp_path / "wrong", secrets_key=wrong_key)
    db_session().expunge_all()
    stored_state = await db_session().scalar(select(BrowserState))
    with monkeypatch.context() as patch:
        # The plane reads its keys through druks.database at each use.
        patch.setattr(database, "get_settings", lambda: wrong_settings)
        with pytest.raises(SecretDecryptError):
            stored_state.storage_state.decrypt()
    assert json.loads(stored_state.storage_state.decrypt())["cookies"][0]["value"] == "secret"


async def test_bearer_pat_reads_profiles_but_cannot_change_them(tmp_path, admin):
    settings = make_settings(
        tmp_path,
        identity={"mode": "header", "header": "X-Edge-Email"},
    )
    profile = await make_profile(admin, "archive.example")
    _, token = await PersonalAccessToken.create(admin.session, account_id=admin.id, name="agent")
    await db_session().commit()
    headers = {"Authorization": f"Bearer {token}"}
    base = f"/api/browsers/profiles/{profile.id}"

    with TestClient(configure_app_for_test(settings=settings, authenticated=False)) as pat_client:
        assert pat_client.get("/api/browsers/profiles", headers=headers).status_code == 200
        changes = (
            pat_client.post(
                "/api/browsers/profiles", json={"site": "pad.example"}, headers=headers
            ),
            pat_client.patch(base, json={"isReadOnly": False}, headers=headers),
            pat_client.post(f"{base}/login-window", headers=headers),
            pat_client.delete(base, headers=headers),
        )

    assert [response.status_code for response in changes] == [401] * 4
