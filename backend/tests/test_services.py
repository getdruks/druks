import hashlib
import hmac
import html
import json
import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qsl, urlparse

import httpx
import pytest
from conftest import connect_service
from druks.accounts.dependencies import current_account
from druks.accounts.models import Account
from druks.apps import App
from druks.core import tasks
from druks.db import db_session
from druks.mcp.models import McpServer
from druks.notifications.models import Notification
from druks.redis import close_client, get_client
from druks.registry import app_registry, service_registry
from druks.schemas import InstructionOutput
from druks.secrets.datastructures import Audience
from druks.secrets.enums import SecretKind
from druks.secrets.exceptions import MissingSecretError
from druks.secrets.models import VaultSecret
from druks.services import Connection, Service, auth
from druks.services.client import ServiceClient
from druks.services.constants import STOPPED_PREFIX
from druks.services.exceptions import (
    OauthExchangeError,
    OauthRefreshError,
    ServiceAddressError,
    ServiceConnectError,
    ServiceNotConnectedError,
    ServiceStoppedError,
)
from druks.services.github import Github
from druks.services.github.client import GitHubAppClient
from druks.services.github.webhooks import GitHubEvents
from druks.services.health import list_warnings, mark_stopped
from druks.services.oauth import OauthClient, forget_revocation, post_revocation
from druks.settings import configure_settings
from druks.testing import asgi_client, configure_app_for_test, make_settings
from druks.webhooks.deliveries import mark_refusal
from druks.workflows import Instruction
from druks_field_notes.app import FieldNotes
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel, SecretStr
from sqlalchemy import literal, select, text

_PEM = "-----BEGIN RSA PRIVATE KEY-----\nline-one\nline-two\n-----END RSA PRIVATE KEY-----\n"
_SECRET = "hook-secret-value"
_CLIENT = {"client_id": "Iv1.abc", "client_secret": "client-secret-value"}


async def _connect(
    *, app_id="12345", slug="druks-operator", private_key=_PEM, webhook_secret=_SECRET
) -> VaultSecret:
    return await connect_service(
        "github",
        identity={"app_id": app_id, "slug": slug},
        secrets={"private_key": private_key, "webhook_secret": webhook_secret},
    )


async def _github_entry(client) -> dict:
    entries = (await client.get("/api/services")).json()
    return next(entry for entry in entries if entry["slug"] == "github")


async def test_secrets_round_trip_and_rest_is_ciphertext(druks_db):
    await _connect()
    druks_db.expunge_all()

    row = await Github.get()
    assert row.identity["app_id"] == "12345"
    assert row.identity["slug"] == "druks-operator"
    assert row.updated_at
    assert row.secrets["private_key"] == _PEM
    assert row.secrets["webhook_secret"] == _SECRET

    stored = (await druks_db.execute(text("SELECT secrets FROM vault"))).scalar_one()
    assert _PEM.encode() not in bytes(stored)
    assert _SECRET.encode() not in bytes(stored)


async def test_connect_replaces_the_single_github_row(druks_db):
    await _connect()
    await _connect(
        app_id="777", slug="new-slug", private_key="new-pem", webhook_secret="new-secret"
    )
    druks_db.expunge_all()

    count = (await druks_db.execute(text("SELECT count(*) FROM vault"))).scalar_one()
    assert count == 1
    row = await Github.get()
    assert row.identity["app_id"] == "777"
    assert row.identity["slug"] == "new-slug"
    assert row.secrets["private_key"] == "new-pem"
    assert row.secrets["webhook_secret"] == "new-secret"


async def test_get_raises_when_the_service_is_not_connected(druks_db):
    with pytest.raises(ServiceNotConnectedError, match="github is not connected"):
        await Github.get()


async def test_client_factory_resolves_only_the_row(druks_db):
    await _connect()

    client = await Github.get_app_client()

    assert client._app_id == "12345"
    assert client._app.auth.private_key == _PEM
    assert client._slug == "druks-operator"


async def test_client_factory_raises_the_typed_error_when_absent(druks_db):
    with pytest.raises(ServiceNotConnectedError):
        await Github.get_client("acme/app")


def _events(body: bytes, signature: str, tmp_path) -> GitHubEvents:
    events = GitHubEvents(
        request=SimpleNamespace(headers={"x-hub-signature-256": signature}),  # type: ignore[arg-type]
        kwargs={},
        settings=make_settings(tmp_path),
    )
    events.raw_body = body
    return events


async def test_webhook_accepts_the_row_secrets_signature(druks_db, tmp_path):
    await _connect()
    body = b'{"hello":"world"}'
    signature = "sha256=" + hmac.new(_SECRET.encode(), body, hashlib.sha256).hexdigest()

    assert await _events(body, signature, tmp_path).request_is_authentic()


async def test_webhook_rejects_a_mismatched_signature(druks_db, tmp_path):
    await _connect()

    with pytest.raises(HTTPException) as raised:
        await _events(b"{}", "sha256=bogus", tmp_path).request_is_authentic()

    assert raised.value.status_code == 401


async def test_webhook_rejects_a_missing_identity_before_dispatch(druks_db, tmp_path):
    with pytest.raises(HTTPException) as raised:
        await _events(b"{}", "sha256=anything", tmp_path).request_is_authentic()

    assert raised.value.status_code == 401
    assert "not connected" in raised.value.detail


async def test_webhook_rejects_a_delivery_when_the_app_has_no_webhook_secret(druks_db, tmp_path):
    await connect_service(
        "github",
        identity={"app_id": "12345", "slug": "druks-operator"},
        secrets={"private_key": _PEM},
    )

    with pytest.raises(HTTPException) as raised:
        await _events(b"{}", "sha256=anything", tmp_path).request_is_authentic()

    assert raised.value.status_code == 401
    assert "no webhook secret" in raised.value.detail


def _mock_authenticated_app(monkeypatch, slug: str = "druks-operator") -> None:
    async def _slug(self) -> str:
        return slug

    monkeypatch.setattr(GitHubAppClient, "get_authenticated_app_slug", _slug)
    monkeypatch.setattr(GitHubAppClient, "list_installation_accounts", AsyncMock(return_value=()))


async def test_list_reports_each_declared_service(druks_client: httpx.AsyncClient):
    entry = await _github_entry(druks_client)

    assert entry["connected"] is False
    assert not entry["isSetUp"]
    assert entry["sharedMethods"] == ["jwt"]
    assert entry["webhookSecretStoredIn"] is None
    assert entry["connectedMethod"] is None
    assert entry["returnsCredentials"] and entry["hasInstall"]
    assert entry["logo"] == "/api/services/github/logo"
    logo = await druks_client.get(entry["logo"])
    assert logo.status_code == 200
    assert logo.headers["content-type"] == "image/svg+xml"
    assert "max-age=" in logo.headers["cache-control"]
    assert entry["facts"] == {}
    assert not entry["connectedAt"]
    assert [field["name"] for field in entry["fields"]] == [
        "app_id",
        "webhook_secret",
        "private_key",
        "client_id",
        "client_secret",
    ]
    assert [field["type"] for field in entry["fields"]] == [
        "str",
        "secret",
        "secret",
        "str",
        "secret",
    ]
    assert [field["label"] for field in entry["fields"]] == [
        "App ID",
        "Webhook secret",
        "Private key (PEM)",
        "Client ID",
        "Client secret",
    ]
    assert [field["multiline"] for field in entry["fields"]] == [
        False,
        False,
        True,
        False,
        False,
    ]


async def test_post_authenticates_then_creates_the_row(
    druks_client: httpx.AsyncClient, druks_db, monkeypatch
):
    _mock_authenticated_app(monkeypatch)

    response = await druks_client.post(
        "/api/services/github",
        json={**_CLIENT, "app_id": "12345", "private_key": _PEM, "webhook_secret": _SECRET},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["connected"] is True
    # A new App is installed nowhere yet, and the card says so.
    assert body["facts"] == {
        "app_id": "12345",
        "client_id": "Iv1.abc",
        "slug": "druks-operator",
        "installations": [],
    }
    # No response carries a pasted secret.
    assert _PEM not in response.text
    assert _SECRET not in response.text
    assert "client-secret-value" not in response.text

    connected = await _github_entry(druks_client)
    assert connected["connected"] is True
    assert connected["facts"]["slug"] == "druks-operator"


async def test_post_replaces_an_existing_row(
    druks_client: httpx.AsyncClient, druks_db, monkeypatch
):
    await _connect()
    _mock_authenticated_app(monkeypatch, slug="replacement-app")

    response = await druks_client.post(
        "/api/services/github",
        json={**_CLIENT, "app_id": "777", "private_key": "new-pem", "webhook_secret": "new-secret"},
    )

    assert response.status_code == 200
    assert response.json()["facts"] == {
        "app_id": "777",
        "client_id": "Iv1.abc",
        "slug": "replacement-app",
        "installations": [],
    }


async def test_post_rejects_an_unknown_service(druks_client: httpx.AsyncClient):
    response = await druks_client.post("/api/services/nope", json={"anything": "x"})

    assert response.status_code == 404


async def test_invalid_credentials_preserve_the_previous_row(
    druks_client: httpx.AsyncClient, druks_db, monkeypatch
):
    await _connect()

    async def _rejected(self) -> str:
        raise RuntimeError("boom-marker bad credentials")

    monkeypatch.setattr(GitHubAppClient, "get_authenticated_app_slug", _rejected)

    response = await druks_client.post(
        "/api/services/github",
        json={**_CLIENT, "app_id": "999", "private_key": "bad-pem", "webhook_secret": "bad-secret"},
    )

    assert response.status_code == 422
    assert "credentials" in response.json()["detail"]
    # The failure detail never echoes the submitted values or the raw error.
    assert "boom-marker" not in response.text
    assert "bad-pem" not in response.text

    druks_db.expunge_all()
    row = await Github.get()
    assert row.identity["app_id"] == "12345"
    assert row.secrets["private_key"] == _PEM


async def test_a_paste_on_a_connected_card_keeps_the_secrets_it_leaves_blank(
    druks_client: httpx.AsyncClient, druks_db, monkeypatch
):
    # A card connected before the App signed people in holds no client secret, so
    # that one must be typed. The key and the webhook secret it holds stay.
    await _connect()
    _mock_authenticated_app(monkeypatch)
    blanks = {"app_id": "12345", "private_key": "", "webhook_secret": ""}

    short = await druks_client.post(
        "/api/services/github", json={**blanks, "client_id": "Iv1.abc", "client_secret": ""}
    )
    assert (short.status_code, short.json()["detail"]) == (422, "Enter Client secret.")

    response = await druks_client.post("/api/services/github", json={**blanks, **_CLIENT})

    assert response.status_code == 200
    assert response.json()["facts"] == {
        "app_id": "12345",
        "client_id": "Iv1.abc",
        "slug": "druks-operator",
        "installations": [],
    }
    druks_db.expunge_all()
    row = await Github.get()
    assert row.secrets == {
        "client_secret": "client-secret-value",
        "private_key": _PEM,
        "webhook_secret": _SECRET,
    }


async def test_blank_fields_are_rejected_without_touching_github(
    druks_client: httpx.AsyncClient, druks_db, monkeypatch
):
    async def _never(self) -> str:
        raise AssertionError("blank fields must not reach GitHub")

    monkeypatch.setattr(GitHubAppClient, "get_authenticated_app_slug", _never)

    response = await druks_client.post(
        "/api/services/github",
        json={"app_id": " ", "private_key": "", "webhook_secret": ""},
    )

    assert response.status_code == 422
    assert response.json()["detail"] == (
        "Enter App ID, Private key (PEM), Client ID, Client secret."
    )
    with pytest.raises(ServiceNotConnectedError):
        await Github.get()


def _manifest_from(page: str) -> dict:
    value = page.partition('name="manifest" value="')[2].partition('">')[0]
    return json.loads(html.unescape(value))


async def test_manifest_page_submits_the_documented_app_to_github(
    druks_client: httpx.AsyncClient, tmp_path
):
    configure_settings(make_settings(tmp_path, urls={"endpoint": "https://druks.example/"}))

    response = await druks_client.get("/api/core/services/github/manifest")

    assert response.status_code == 200
    assert 'action="https://github.com/settings/apps/new"' in response.text
    manifest = _manifest_from(response.text)
    assert manifest["name"] == "druks"
    assert manifest["url"] == "https://druks.example"
    assert (
        manifest["redirect_url"]
        == "https://druks.example/api/core/services/github/manifest/callback"
    )
    assert manifest["hook_attributes"] == {
        "url": "https://druks.example/_external/github/events/",
        "active": True,
    }
    assert manifest["callback_urls"] == ["https://druks.example/api/oauth/callback"]
    assert manifest["public"] is False
    assert manifest["default_permissions"]["contents"] == "write"
    assert manifest["default_permissions"]["repository_creation"] == "write"
    assert manifest["default_permissions"]["administration"] == "read"
    assert "pull_request_review" in manifest["default_events"]


async def test_manifest_page_prefers_the_webhook_host_for_deliveries(
    druks_client: httpx.AsyncClient, tmp_path
):
    configure_settings(
        make_settings(
            tmp_path,
            urls={"endpoint": "https://druks.example", "webhook_host": "hooks.druks.example"},
        )
    )

    manifest = _manifest_from((await druks_client.get("/api/core/services/github/manifest")).text)

    assert (
        manifest["hook_attributes"]["url"] == "https://hooks.druks.example/_external/github/events/"
    )


async def test_manifest_page_gives_a_local_install_no_webhook(
    druks_client: httpx.AsyncClient, tmp_path
):
    configure_settings(make_settings(tmp_path, urls={"endpoint": "http://127.0.0.1:8001"}))

    manifest = _manifest_from((await druks_client.get("/api/core/services/github/manifest")).text)

    assert "hook_attributes" not in manifest
    assert "default_events" not in manifest
    assert manifest["callback_urls"] == ["http://127.0.0.1:8001/api/oauth/callback"]


async def test_manifest_page_lets_the_operator_target_an_org(
    druks_client: httpx.AsyncClient, tmp_path
):
    # The org lives on the page, not in the card: naming one reroutes the
    # form to that org's create URL, and the input itself never reaches GitHub.
    configure_settings(make_settings(tmp_path, urls={"endpoint": "https://druks.example"}))

    response = await druks_client.get("/api/core/services/github/manifest")

    assert '<input name="org">' in response.text
    assert "https://github.com/organizations/" in response.text
    assert "this.elements.org.disabled = true" in response.text


async def test_manifest_page_refuses_without_an_endpoint(druks_client: httpx.AsyncClient):
    response = await druks_client.get("/api/core/services/github/manifest")

    assert response.status_code == 409
    assert "urls.endpoint" in response.json()["detail"]


async def test_manifest_callback_exchanges_the_code_and_connects(
    druks_client: httpx.AsyncClient, druks_db, monkeypatch
):
    # A new App is another OAuth client: the sign-ins through the old one go.
    await _connect()
    old_sign_in = await VaultSecret.connect(
        db_session(),
        Audience.service("github"),
        account_id=None,
        refresh_token="ghr",
        scopes=[],
    )
    _mock_authenticated_app(monkeypatch, slug="druks")
    exchanged = []

    async def fake_post(self, url, **kwargs):
        exchanged.append(url)
        return httpx.Response(
            200,
            json={
                "id": 4242,
                "slug": "druks",
                "client_id": "Iv1.abc",
                "client_secret": "client-secret-value",
                "pem": _PEM,
                "webhook_secret": _SECRET,
                "html_url": "https://github.com/apps/druks",
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    response = await druks_client.get(
        "/api/core/services/github/manifest/callback", params={"code": "fresh-code"}
    )

    assert response.status_code == 200
    assert exchanged == ["https://api.github.com/app-manifests/fresh-code/conversions"]
    assert "/api/oauth/github/install" in response.text
    # The connect card listens per service on the shared channel.
    assert "BroadcastChannel('druks-service-connect')" in response.text
    assert 'postMessage({ slug: "github", reason: null })' in response.text
    # The page never carries the stored secrets.
    assert "line-one" not in response.text
    assert _SECRET not in response.text
    assert "client-secret-value" not in response.text
    druks_db.expunge_all()
    row = await Github.get()
    assert row.identity == {
        "app_id": "4242",
        "slug": "druks",
        "client_id": "Iv1.abc",
        "installations": [],
    }
    assert row.secrets == {
        "client_secret": "client-secret-value",
        "private_key": _PEM,
        "webhook_secret": _SECRET,
    }
    db_session().expunge_all()
    revoked = await db_session().get(VaultSecret, old_sign_in.id)
    assert revoked.revoked_reason == "client_replaced"


async def test_manifest_callback_connects_an_app_with_no_webhook(
    druks_client: httpx.AsyncClient, druks_db, monkeypatch
):
    # GitHub answers null for the webhook secret of an App with no webhook.
    _mock_authenticated_app(monkeypatch, slug="druks")

    async def fake_post(self, url, **kwargs):
        return httpx.Response(
            200,
            json={
                "id": 4242,
                "client_id": "Iv1.abc",
                "client_secret": "client-secret-value",
                "pem": _PEM,
                "webhook_secret": None,
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    response = await druks_client.get(
        "/api/core/services/github/manifest/callback", params={"code": "fresh-code"}
    )

    assert response.status_code == 200
    druks_db.expunge_all()
    assert (await Github.get()).secrets == {
        "client_secret": "client-secret-value",
        "private_key": _PEM,
    }


async def test_manifest_callback_rejects_a_dead_code(
    druks_client: httpx.AsyncClient, druks_db, monkeypatch
):
    async def fake_post(self, url, **kwargs):
        return httpx.Response(404, json={"message": "Not Found"})

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    response = await druks_client.get(
        "/api/core/services/github/manifest/callback", params={"code": "stale"}
    )

    assert response.status_code == 400
    assert "Create it at GitHub again" in response.json()["detail"]
    with pytest.raises(ServiceNotConnectedError):
        await Github.get()


async def test_get_oauth_client_reads_the_connected_identity(declared_services, druks_db):
    class Acme(Service):
        class Authentication(auth.Authentication):
            sign_in = auth.SignIn(
                authorization_endpoint="https://acme.test/authorize",
                token_endpoint="https://acme.test/token",
                basic_auth=True,
                extra_authorize_params={"access_type": "offline"},
            )

    await connect_service(
        "acme", identity={"client_id": "id-1"}, secrets={"client_secret": "sec-1"}
    )

    client = await Acme.get_oauth_client()

    assert client.provider == "acme"
    assert client.authorization_endpoint == "https://acme.test/authorize"
    assert client.token_endpoint == "https://acme.test/token"
    assert client.client_id == "id-1"
    assert client.client_secret == "sec-1"
    assert client.basic_auth is True
    assert client.extra_authorize_params == {"access_type": "offline"}


def test_a_service_names_its_settings_fields(declared_services):
    class Acme(Service):
        class Settings(BaseModel):
            base_url: str
            api_token: SecretStr

    assert Acme.fields.api_token.is_secret
    assert Acme.fields.api_token.secret_name == "acme_api_token"
    assert not Acme.fields.base_url.is_secret


def test_a_service_keeps_the_title_that_it_declares(declared_services):
    class Acmecorp(Service):
        title = "AcmeCorp"

        class Settings(BaseModel):
            url: str

    class Acme(Service):
        class Settings(BaseModel):
            url: str

    assert (Acmecorp.title, Acme.title) == ("AcmeCorp", "Acme")


async def test_a_service_secret_issues_under_its_field_name(declared_services, druks_db):
    class Acme(Service):
        class Settings(BaseModel):
            api_token: SecretStr
            webhook_secret: SecretStr

    row = await connect_service(
        "acme", identity={}, secrets={"api_token": "token-1", "webhook_secret": "hook-1"}
    )

    assert await row.issue_token((), name=Acme.fields.api_token.secret_name) == ("token-1", None)
    # No other name says which of the two secrets a box gets.
    with pytest.raises(MissingSecretError, match="holds 2 secrets"):
        await row.issue_token((), name="acme")


async def test_a_service_with_one_secret_issues_it_under_any_name(declared_services, druks_db):
    class Acme(Service):
        class Settings(BaseModel):
            api_key: SecretStr

    row = await connect_service("acme", identity={}, secrets={"api_key": "key-1"})

    assert await row.issue_token((), name="billing_token") == ("key-1", None)


async def test_a_service_issues_nothing_under_a_field_that_its_card_lacks(
    declared_services, druks_db
):
    class Acme(Service):
        class Settings(BaseModel):
            api_key: SecretStr
            signing_secret: SecretStr

    # An admin connected the card before the service had the second field.
    row = await connect_service("acme", identity={}, secrets={"api_key": "key-1"})

    with pytest.raises(MissingSecretError) as refused:
        await row.issue_token((), name=Acme.fields.signing_secret.secret_name)

    assert str(refused.value) == (
        "The card of acme holds no 'signing_secret'. Paste it in Settings → Connections."
    )


async def test_github_issues_no_token_without_a_repo(druks_db):
    row = await connect_service(
        "github", identity={"app_id": "1", "slug": "druks-operator"}, secrets={"private_key": "pem"}
    )

    with pytest.raises(MissingSecretError, match="names none"):
        await row.issue_token((), name="github")


def test_the_service_lists_the_app_whose_instruction_uses_its_key(
    declared_services, declared_apps, registered_apps
):
    class Acme(Service):
        host = "api.acme.test"

        class Authentication(auth.Authentication):
            api_key = auth.ApiKey()

    class Reports(App):
        name = "reports"
        package = "acme_reports"
        draft = Instruction(contract=InstructionOutput, secrets=(Acme.fields.api_key,))

    app_registry.register(Reports)
    assert Acme.list_used_by() == {"reports"}


def test_an_agent_holds_only_a_secret_of_a_service_with_a_host(declared_services):
    class Acme(Service):
        class Settings(BaseModel):
            base_url: str
            api_key: SecretStr

    with pytest.raises(TypeError, match="Acme must declare `host`"):
        Instruction(contract=InstructionOutput, secrets=(Acme.fields.api_key,))

    Acme.host = "api.acme.test"
    with pytest.raises(TypeError, match="Acme.fields.base_url is not a secret field"):
        Instruction(contract=InstructionOutput, secrets=(Acme.fields.base_url,))
    with pytest.raises(TypeError, match="Github.fields.private_key belongs to an App key"):
        Instruction(contract=InstructionOutput, secrets=(Github.fields.private_key,))


async def test_oauth_service_declarations_fail_loudly(declared_services):
    with pytest.raises(TypeError, match="webhook_secret_stored_in names"):

        class Misspelt(Service):
            webhook_secret_stored_in = "client_secrte"

    with pytest.raises(TypeError, match="authorization_endpoint"):

        class HalfDeclared(Service):
            class Authentication(auth.Authentication):
                sign_in = auth.SignIn(token_endpoint="https://acme.test/token")

    with pytest.raises(TypeError, match="names a method 'key'"):

        class Misnamed(Service):
            class Authentication(auth.Authentication):
                key = auth.ApiKey()

    with pytest.raises(TypeError, match="both oauth and sign_in"):

        class Both(Service):
            class Authentication(auth.Authentication):
                oauth = auth.Oauth(
                    authorization_endpoint="https://acme.test/authorize",
                    token_endpoint="https://acme.test/token",
                )
                sign_in = auth.SignIn(
                    authorization_endpoint="https://acme.test/authorize",
                    token_endpoint="https://acme.test/token",
                )

    with pytest.raises(TypeError, match="keys by"):

        class Named(Service):
            name = "named"

            class Settings(BaseModel):
                api_key: SecretStr

    class Plain(Service):
        class Settings(BaseModel):
            api_key: SecretStr

    with pytest.raises(TypeError, match="no OAuth client"):
        await Plain.get_oauth_client()


def test_abstract_base_shares_declarations_without_registering(declared_services):
    class AcmeBase(Service):
        abstract = True

        class Authentication(auth.Authentication):
            sign_in = auth.SignIn(
                authorization_endpoint="https://acme.test/authorize",
                token_endpoint="https://acme.test/token",
            )

    class Mail(AcmeBase):
        slug = "acme_mail"

    assert service_registry.get("acme_mail") is Mail
    assert Mail.abstract is False
    assert Mail.Authentication.sign_in is AcmeBase.Authentication.sign_in
    assert Mail.Authentication.service is Mail
    assert list(Mail.settings_model.model_fields) == ["client_id", "client_secret"]

    with pytest.raises(TypeError, match="abstract"):

        class Pinned(Service):
            abstract = True
            slug = "pinned"


async def test_with_scopes_declares_the_union_and_reads_connections(declared_services, monkeypatch):
    class Acme(Service):
        class Authentication(auth.Authentication):
            sign_in = auth.SignIn(
                authorization_endpoint="https://acme.test/authorize",
                token_endpoint="https://acme.test/token",
                identity_endpoint="https://acme.test/whoami",
                identity_key="sub",
            )

    class NightWatch:
        name = "night_watch"
        acme = Acme.with_scopes("profile.read", "posts.write")

    class Digest:
        name = "digest"
        acme = Acme.with_scopes("profile.read")

    monkeypatch.setattr("druks.services.base.iter_apps", lambda: [NightWatch, Digest])

    assert NightWatch.acme.scopes == ("profile.read", "posts.write")
    assert Acme.scopes() == ("posts.write", "profile.read")
    assert [declaration.label for declaration in Acme.declarations()] == [
        "night_watch.acme",
        "digest.acme",
    ]

    account = await Account.get_or_create(db_session(), "night@acme.test")
    row = await VaultSecret.connect(
        db_session(),
        Audience.service("acme"),
        account_id=account.id,
        refresh_token="rt-1",
        scopes=["profile.read"],
        identity={"email": "night@acme.test"},
    )
    connections = await NightWatch.acme.list_for_account(account)
    assert [connection.id for connection in connections] == [row.id]
    assert connections[0].scopes == ["profile.read"]
    assert connections[0].row.identity == {"email": "night@acme.test"}
    assert connections[0].account_id == account.id
    assert (await NightWatch.acme.get(row.id)).id == row.id
    assert not await NightWatch.acme.get("missing")

    # The handle serves live connections only; the revoked row survives.
    await row.revoke("user")
    assert not await NightWatch.acme.list_for_account(account)
    assert not await NightWatch.acme.get(row.id)
    assert (await db_session().get(VaultSecret, row.id)).identity == {"email": "night@acme.test"}


async def test_get_identity_without_a_declared_endpoint_is_empty(declared_services):
    class Quiet(Service):
        class Authentication(auth.Authentication):
            sign_in = auth.SignIn(
                authorization_endpoint="https://quiet.test/authorize",
                token_endpoint="https://quiet.test/token",
            )

    assert await Quiet.Authentication.get_identity("at-1") == {}


def test_with_scopes_requires_oauth_endpoints(declared_services):
    class Plain(Service):
        class Settings(BaseModel):
            api_key: SecretStr

    with pytest.raises(TypeError, match="no sign-in"):
        Plain.with_scopes("profile.read")


@pytest.fixture
def acme(declared_services, monkeypatch):
    class Acme(Service):
        class Authentication(auth.Authentication):
            sign_in = auth.SignIn(
                authorization_endpoint="https://acme.test/authorize",
                token_endpoint="https://acme.test/token",
                identity_endpoint="https://acme.test/whoami",
                identity_scopes=("openid",),
                identity_key="sub",
            )

    class NightWatch:
        name = "night_watch"
        acme = Acme.with_scopes("profile.read", "posts.write")
        # One workflow of the app runs on a sign-in.
        workflows = SimpleNamespace(all=lambda: [SimpleNamespace(subject=Connection)])

    monkeypatch.setattr("druks.services.base.iter_apps", lambda: [NightWatch])
    tokens = {
        "access_token": "at-1",
        "refresh_token": "rt-1",
        "expires_in": 3600,
        "scope": "profile.read posts.write",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/whoami":
            return httpx.Response(200, json={"email": "op@acme.test"})
        return httpx.Response(200, json=tokens)

    monkeypatch.setattr(
        "druks.services.oauth._http",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    return Acme


@pytest.mark.parametrize(
    ("owner_username", "can_open", "status_code"),
    [("ana@example.com", True, 200), ("bo@example.com", False, 404), (None, False, 404)],
)
async def test_only_the_owner_can_open_a_connection(
    acme, druks_db, owner_username, can_open, status_code
):
    account = await Account.get_or_create(druks_db, "ana@example.com")
    owner_id = None
    if owner_username:
        owner_id = (await Account.get_or_create(druks_db, owner_username)).id
    row = await VaultSecret.connect(
        druks_db,
        Audience.service(acme.slug),
        account_id=owner_id,
        refresh_token="token",
        scopes=[],
    )
    connection = Connection(acme, row)
    api = FastAPI()
    api.include_router(FieldNotes._get_subject_routes(Connection))
    api.dependency_overrides[current_account] = lambda: account

    async with asgi_client(api) as client:
        response = await client.get(f"/connection/{connection.id}")

    assert connection.is_visible_to(account) is can_open
    assert (
        await druks_db.scalar(select(Connection.is_owned_by(literal(row.id), account))) is can_open
    )
    assert response.status_code == status_code


@pytest.mark.parametrize(
    ("owner_username", "is_visible"), [("ana@example.com", False), (None, True)]
)
async def test_a_caller_with_no_account_sees_only_the_sign_in_of_the_service_itself(
    acme, druks_db, owner_username, is_visible
):
    owner_id = None
    if owner_username:
        owner_id = (await Account.get_or_create(druks_db, owner_username)).id
    row = await VaultSecret.connect(
        druks_db,
        Audience.service(acme.slug),
        account_id=owner_id,
        refresh_token="token",
        scopes=[],
    )

    assert Connection(acme, row).is_visible_to(None) is is_visible
    assert (
        await druks_db.scalar(select(Connection.is_owned_by(literal(row.id), None))) is is_visible
    )


@pytest.fixture
def keyed_acme(acme, monkeypatch):
    async def get_identity(authentication, access_token):
        assert authentication is acme.Authentication
        assert access_token == "at-1"
        return {"sub": "account-1", "email": "op@acme.test"}

    monkeypatch.setattr(acme.Authentication, "get_identity", classmethod(get_identity))
    return acme


@pytest.fixture
def oauth_events(monkeypatch):
    events = []

    async def record(name, **kwargs):
        events.append((name, kwargs))

    monkeypatch.setattr("druks.services.routes.publish", record)
    monkeypatch.setattr("druks.secrets.models.publish", record)
    return events


def _complete_oauth_sign_in(client: TestClient, provider: str = "acme") -> None:
    consent = client.get(f"/api/oauth/{provider}/connect", follow_redirects=False)
    state = dict(parse_qsl(urlparse(consent.headers["location"]).query))["state"]
    response = client.get("/api/oauth/callback", params={"state": state, "code": "c-1"})

    assert response.status_code == 200


async def test_oauth_connect_redirects_to_consent_with_the_scope_union(
    tmp_path, acme, druks_db, monkeypatch
):
    await connect_service(
        "acme", identity={"client_id": "id-1"}, secrets={"client_secret": "sec-1"}
    )
    settings = make_settings(tmp_path, urls={"endpoint": "https://druks.example"})
    with TestClient(configure_app_for_test(settings=settings)) as client:
        response = client.get("/api/oauth/acme/connect", follow_redirects=False)

    assert response.status_code == 307
    consent = urlparse(response.headers["location"])
    params = dict(parse_qsl(consent.query))
    assert response.headers["location"].startswith("https://acme.test/authorize?")
    assert params["scope"] == "openid posts.write profile.read"
    assert params["redirect_uri"] == "https://druks.example/api/oauth/callback"


def test_oauth_connect_guards(tmp_path, acme, druks_db):
    with TestClient(configure_app_for_test(settings=make_settings(tmp_path))) as client:
        assert client.get("/api/oauth/github_reviewer/connect").status_code == 404
        # No urls.endpoint configured.
        assert client.get("/api/oauth/acme/connect").status_code == 409

    settings = make_settings(tmp_path, urls={"endpoint": "https://druks.example"})
    with TestClient(configure_app_for_test(settings=settings)) as client:
        # The client credentials are not connected yet.
        response = client.get("/api/oauth/acme/connect", follow_redirects=False)
        assert response.status_code == 409
        assert "not connected" in response.text


def test_a_failed_connect_renders_an_operator_page(tmp_path, acme, druks_db):
    with TestClient(configure_app_for_test(settings=make_settings(tmp_path))) as client:
        # The connect door is reached full-page, so a failure is a page that
        # names the fix — the dashboard chrome, not the JSON envelope.
        page = client.get("/api/oauth/acme/connect", follow_redirects=False)
        assert page.status_code == 409
        assert page.headers["content-type"].startswith("text/html")
        assert "urls.endpoint" in page.text
        assert '<div class="wordmark">druks</div>' in page.text

        # The callback is a browser stop too — an answer to no open consent renders a page.
        denied = client.get(
            "/api/oauth/callback", params={"state": "s", "code": "c", "error": "denied"}
        )
        assert denied.status_code == 400
        assert denied.headers["content-type"].startswith("text/html")
        assert "start the connect flow again" in denied.text


def test_a_failed_callback_logs_its_reason_without_the_code_or_the_state(
    tmp_path, acme, druks_db, caplog
):
    with TestClient(configure_app_for_test(settings=make_settings(tmp_path))) as client:
        page = client.get("/api/oauth/callback", params={"state": "stale-s", "code": "secret-c"})

    assert page.status_code == 400
    [record] = [record for record in caplog.records if record.name == "druks.api.errors"]
    assert record.getMessage() == (
        "oauth page failure: 400 /api/oauth/callback: OAuth exchange for 'oauth' failed: "
        "unknown or expired state; start the connect flow again. Connect it again."
    )


async def test_oauth_callback_creates_and_reconnects_a_connection(
    tmp_path, acme, druks_db, oauth_events
):
    await connect_service(
        "acme", identity={"client_id": "id-1"}, secrets={"client_secret": "sec-1"}
    )
    await close_client()
    settings = make_settings(tmp_path, urls={"endpoint": "https://druks.example"})
    with TestClient(configure_app_for_test(settings=settings)) as client:
        consent = client.get("/api/oauth/acme/connect", follow_redirects=False).headers["location"]
        state = dict(parse_qsl(urlparse(consent).query))["state"]
        page = client.get("/api/oauth/callback", params={"state": state, "code": "c-1"})
        assert page.status_code == 200
        assert "BroadcastChannel('druks-service-connect')" in page.text
        # The state is single-use; a denied consent lands loudly.
        assert (
            client.get("/api/oauth/callback", params={"state": state, "code": "c-1"}).status_code
            == 400
        )
        assert (
            client.get(
                "/api/oauth/callback", params={"state": "s", "code": "c", "error": "denied"}
            ).status_code
            == 400
        )

        [connection] = await VaultSecret.list_connections(db_session(), Audience.service("acme"))
        assert connection.secrets["refresh_token"] == "rt-1"
        assert connection.identity == {"email": "op@acme.test"}
        assert connection.scopes == ["profile.read", "posts.write"]

        # Reconsent through the same connection replaces its tokens and
        # revokes the stale kept access token.
        kept = Audience.oauth(connection.id)
        await VaultSecret.store(
            db_session(),
            SecretKind.STATIC,
            kept,
            secrets={"value": "at-stale"},
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
        reconnect = client.get(
            f"/api/oauth/acme/connect?connection={connection.id}", follow_redirects=False
        )
        state = dict(parse_qsl(urlparse(reconnect.headers["location"]).query))["state"]
        finish = client.get("/api/oauth/callback", params={"state": state, "code": "c-2"})
        assert finish.status_code == 200
        assert len(await VaultSecret.list_connections(db_session(), Audience.service("acme"))) == 1

    assert [name for name, _ in oauth_events] == ["oauth.connected", "oauth.connected"]
    fresh, reconsent = (kwargs for _, kwargs in oauth_events)
    assert fresh == {
        "provider": "acme",
        "connection_id": connection.id,
        "account_id": connection.account_id,
        "reconsent": False,
    }
    assert reconsent["reconsent"] is True
    assert reconsent["connection_id"] == connection.id
    assert not await VaultSecret.get_token(db_session(), kept)


async def test_oauth_connect_rejects_an_unknown_or_another_accounts_reconnect_target(
    tmp_path, acme, druks_db
):
    await connect_service(
        "acme", identity={"client_id": "id-1"}, secrets={"client_secret": "sec-1"}
    )
    other = await Account.get_or_create(druks_db, "other@example.com")
    connection = await VaultSecret.connect(
        druks_db,
        Audience.service("acme"),
        account_id=other.id,
        refresh_token="rt",
        scopes=[],
    )
    settings = make_settings(tmp_path, urls={"endpoint": "https://druks.example"})
    with TestClient(configure_app_for_test(settings=settings)) as client:
        assert client.get("/api/oauth/acme/connect?connection=zzz").status_code == 404
        response = client.get(
            f"/api/oauth/acme/connect?connection={connection.id}", follow_redirects=False
        )
        assert response.status_code == 404


async def test_fresh_sign_in_with_matching_identity_resurrects_revoked_connection(
    tmp_path, keyed_acme, druks_db, oauth_events
):
    await connect_service(
        keyed_acme.slug, identity={"client_id": "id-1"}, secrets={"client_secret": "sec-1"}
    )
    account = await Account.get_or_create(druks_db, "op@example.com")
    connection = await VaultSecret.connect(
        db_session(),
        Audience.service(keyed_acme.slug),
        account_id=account.id,
        refresh_token="rt-old",
        scopes=["profile.read"],
        identity={"sub": "account-1"},
    )
    connection_id = connection.id
    await connection.revoke("user")
    settings = make_settings(tmp_path, urls={"endpoint": "https://druks.example"})

    with TestClient(configure_app_for_test(settings=settings)) as client:
        _complete_oauth_sign_in(client, keyed_acme.slug)

    db_session().expunge_all()
    resurrected = await db_session().get(VaultSecret, connection_id)
    assert resurrected
    assert not resurrected.revoked_at
    assert not resurrected.revoked_reason
    assert resurrected.secrets["refresh_token"] == "rt-1"
    assert [
        row.id
        for row in await VaultSecret.list_connections(
            db_session(), Audience.service(keyed_acme.slug)
        )
    ] == [connection_id]
    assert len(await VaultSecret.list_owned_by(db_session(), account.id)) == 1
    assert oauth_events[-1] == (
        "oauth.connected",
        {
            "provider": keyed_acme.slug,
            "connection_id": connection_id,
            "account_id": account.id,
            "reconsent": True,
        },
    )


async def test_matching_fresh_sign_in_lands_on_live_connection_and_evicts_cached_token(
    tmp_path, keyed_acme, druks_db, oauth_events, monkeypatch
):
    await connect_service(
        keyed_acme.slug, identity={"client_id": "id-1"}, secrets={"client_secret": "sec-1"}
    )
    account = await Account.get_or_create(druks_db, "op@example.com")
    connection = await VaultSecret.connect(
        db_session(),
        Audience.service(keyed_acme.slug),
        account_id=account.id,
        refresh_token="rt-old",
        scopes=["profile.read"],
        identity={"sub": "account-1"},
    )
    connection_id = connection.id
    evicted_connection_ids = []

    async def record_eviction(oauth_client, session, evicted_connection_id):
        assert oauth_client.provider == keyed_acme.slug
        evicted_connection_ids.append(evicted_connection_id)

    monkeypatch.setattr(OauthClient, "evict_access_token", record_eviction)
    settings = make_settings(tmp_path, urls={"endpoint": "https://druks.example"})

    with TestClient(configure_app_for_test(settings=settings)) as client:
        _complete_oauth_sign_in(client, keyed_acme.slug)

    db_session().expunge_all()
    reconnected = await db_session().get(VaultSecret, connection_id)
    assert reconnected
    assert reconnected.secrets["refresh_token"] == "rt-1"
    assert len(await VaultSecret.list_owned_by(db_session(), account.id)) == 1
    assert evicted_connection_ids == [connection_id]
    assert oauth_events[-1][1]["connection_id"] == connection_id
    assert oauth_events[-1][1]["reconsent"] is True


async def test_fresh_sign_in_with_live_and_revoked_identity_matches_lands_on_live_connection(
    tmp_path, keyed_acme, druks_db, oauth_events
):
    await connect_service(
        keyed_acme.slug, identity={"client_id": "id-1"}, secrets={"client_secret": "sec-1"}
    )
    account = await Account.get_or_create(druks_db, "op@example.com")
    live = await VaultSecret.connect(
        db_session(),
        Audience.service(keyed_acme.slug),
        account_id=account.id,
        refresh_token="rt-live-old",
        scopes=["profile.read"],
        identity={"sub": "account-1"},
    )
    live_id = live.id
    revoked = await VaultSecret.connect(
        db_session(),
        Audience.service(keyed_acme.slug),
        account_id=account.id,
        refresh_token="rt-revoked-old",
        scopes=["profile.read"],
        identity={"sub": "account-1"},
    )
    revoked_id = revoked.id
    await revoked.revoke("user")
    settings = make_settings(tmp_path, urls={"endpoint": "https://druks.example"})

    with TestClient(configure_app_for_test(settings=settings)) as client:
        _complete_oauth_sign_in(client, keyed_acme.slug)

    db_session().expunge_all()
    reconnected = await db_session().get(VaultSecret, live_id)
    still_revoked = await db_session().get(VaultSecret, revoked_id)
    assert reconnected
    assert still_revoked
    assert reconnected.secrets["refresh_token"] == "rt-1"
    assert still_revoked.revoked_at
    assert "refresh_token" not in still_revoked.secrets
    assert len(await VaultSecret.list_owned_by(db_session(), account.id)) == 2
    assert oauth_events[-1][1]["connection_id"] == live_id
    assert oauth_events[-1][1]["reconsent"] is True


async def test_fresh_sign_in_without_the_declared_identity_fact_creates_a_new_connection(
    tmp_path, acme, druks_db, oauth_events
):
    await connect_service(
        acme.slug, identity={"client_id": "id-1"}, secrets={"client_secret": "sec-1"}
    )
    account = await Account.get_or_create(druks_db, "op@example.com")
    revoked = await VaultSecret.connect(
        db_session(),
        Audience.service(acme.slug),
        account_id=account.id,
        refresh_token="rt-old",
        scopes=["profile.read"],
        identity={"sub": "account-1"},
    )
    revoked_id = revoked.id
    await revoked.revoke("user")
    settings = make_settings(tmp_path, urls={"endpoint": "https://druks.example"})

    with TestClient(configure_app_for_test(settings=settings)) as client:
        _complete_oauth_sign_in(client, acme.slug)

    db_session().expunge_all()
    [created] = await VaultSecret.list_connections(db_session(), Audience.service(acme.slug))
    assert created.id != revoked_id
    assert len(await VaultSecret.list_owned_by(db_session(), account.id)) == 2
    assert (await db_session().get(VaultSecret, revoked_id)).revoked_at
    assert oauth_events[-1][1]["connection_id"] == created.id
    assert oauth_events[-1][1]["reconsent"] is False


@pytest.mark.parametrize(
    ("multiple_accounts", "reasons"), [(True, ["", ""]), (False, ["replaced", ""])]
)
async def test_a_new_sign_in_ends_the_other_sign_ins_only_at_a_service_with_one_account(
    tmp_path, keyed_acme, druks_db, oauth_events, monkeypatch, multiple_accounts, reasons
):
    sign_in = replace(keyed_acme.Authentication.sign_in, multiple_accounts=multiple_accounts)
    monkeypatch.setattr(keyed_acme.Authentication, "sign_in", sign_in)
    await connect_service(
        keyed_acme.slug, identity={"client_id": "id-1"}, secrets={"client_secret": "sec-1"}
    )
    audience = Audience.service(keyed_acme.slug)
    account = await Account.get_or_create(druks_db, "op@example.com")
    colleague = await Account.get_or_create(druks_db, "bea@example.com")
    for owner, subject in [(account, "account-0"), (colleague, "account-9")]:
        await VaultSecret.connect(
            db_session(),
            audience,
            account_id=owner.id,
            refresh_token="rt-old",
            scopes=["profile.read"],
            identity={"sub": subject},
        )
    settings = make_settings(tmp_path, urls={"endpoint": "https://druks.example"})

    with TestClient(configure_app_for_test(settings=settings)) as client:
        _complete_oauth_sign_in(client, keyed_acme.slug)

    db_session().expunge_all()
    owned = await VaultSecret.list_owned_by(db_session(), account.id)
    assert [row.identity["sub"] for row in owned] == ["account-0", "account-1"]
    assert [row.revoked_reason for row in owned] == reasons
    [kept] = await VaultSecret.list_owned_by(db_session(), colleague.id)
    assert not kept.revoked_at


async def test_fresh_sign_in_after_revoke_creates_a_new_connection(
    tmp_path, acme, druks_db, oauth_events
):
    await connect_service(
        "acme", identity={"client_id": "id-1"}, secrets={"client_secret": "sec-1"}
    )
    settings = make_settings(tmp_path, urls={"endpoint": "https://druks.example"})
    with TestClient(configure_app_for_test(settings=settings)) as client:
        _complete_oauth_sign_in(client)
        [first] = await VaultSecret.list_connections(db_session(), Audience.service("acme"))
        assert client.delete(f"/api/oauth/connections/{first.id}").status_code == 204

        # The identity facts do not include "sub", so the sign-in cannot
        # match the existing row. The revoked row stays as history.
        _complete_oauth_sign_in(client)
        [live] = await VaultSecret.list_connections(db_session(), Audience.service("acme"))
        assert live.id != first.id
        assert len(await VaultSecret.list_owned_by(db_session(), live.account_id)) == 2

    events = [name for name, _ in oauth_events]
    assert events == ["oauth.connected", "oauth.disconnected", "oauth.connected"]
    assert oauth_events[-1][1] == {
        "provider": "acme",
        "connection_id": live.id,
        "account_id": live.account_id,
        "reconsent": False,
    }


async def test_reconsent_returns_a_revoked_connection_to_life(
    tmp_path, acme, druks_db, oauth_events
):
    await connect_service(
        "acme", identity={"client_id": "id-1"}, secrets={"client_secret": "sec-1"}
    )
    settings = make_settings(tmp_path, urls={"endpoint": "https://druks.example"})
    with TestClient(configure_app_for_test(settings=settings)) as client:
        _complete_oauth_sign_in(client)
        [connection] = await VaultSecret.list_connections(db_session(), Audience.service("acme"))
        assert client.delete(f"/api/oauth/connections/{connection.id}").status_code == 204

        # Reconsent names the row and makes the revoked consent live again.
        reconnect = client.get(
            f"/api/oauth/acme/connect?connection={connection.id}", follow_redirects=False
        )
        state = dict(parse_qsl(urlparse(reconnect.headers["location"]).query))["state"]
        assert (
            client.get("/api/oauth/callback", params={"state": state, "code": "c-2"}).status_code
            == 200
        )

        # The routes wrote in their own transactions; drop stale instances.
        db_session().expunge_all()
        [live] = await VaultSecret.list_connections(db_session(), Audience.service("acme"))
        assert live.id == connection.id
        assert not live.revoked_at
        assert not live.revoked_reason
        assert live.secrets["refresh_token"] == "rt-1"

    assert oauth_events[-1][1] == {
        "provider": "acme",
        "connection_id": live.id,
        "account_id": live.account_id,
        "reconsent": True,
    }


async def test_connections_list_and_revoke(tmp_path, acme, druks_db, oauth_events):
    me = await Account.get_or_create(druks_db, "op@example.com")
    with TestClient(configure_app_for_test(settings=make_settings(tmp_path))) as client:
        row = await VaultSecret.connect(
            db_session(),
            Audience.service("acme"),
            account_id=me.id,
            refresh_token="rt-1",
            scopes=["profile.read"],
        )
        [listed] = client.get("/api/oauth/connections").json()
        assert listed["id"] == row.id
        assert listed["provider"] == "acme"
        assert listed["scopes"] == ["profile.read"]
        assert not listed["revokedAt"]

        assert client.delete(f"/api/oauth/connections/{row.id}").status_code == 204
        assert not await VaultSecret.list_connections(db_session(), Audience.service("acme"))
        # The route revoked in its own transaction; drop the stale instance.
        db_session().expunge_all()
        revoked = await db_session().get(VaultSecret, row.id)
        assert revoked.revoked_at
        assert revoked.revoked_reason == "user"
        assert "refresh_token" not in revoked.secrets
        # The audit read keeps serving the revoked row as history.
        [listed] = client.get("/api/oauth/connections").json()
        assert listed["revokedAt"]
        assert listed["revokedReason"] == "user"
        # Revoking is idempotent: the second delete finds the state true.
        assert client.delete(f"/api/oauth/connections/{row.id}").status_code == 204
        other = await Account.get_or_create(druks_db, "other@example.com")
        theirs = await VaultSecret.connect(
            db_session(),
            Audience.service("acme"),
            account_id=other.id,
            refresh_token="rt-2",
            scopes=[],
        )
        assert client.delete(f"/api/oauth/connections/{theirs.id}").status_code == 404

    assert oauth_events == [
        (
            "oauth.disconnected",
            {"provider": "acme", "connection_id": row.id, "account_id": me.id},
        )
    ]


async def test_a_person_disconnect_ends_the_grant_at_the_provider(
    tmp_path, acme, druks_db, monkeypatch
):
    revocations = []

    def provider(request: httpx.Request) -> httpx.Response:
        revocations.append((str(request.url), dict(parse_qsl(request.content.decode()))))
        return httpx.Response(200)

    monkeypatch.setattr(
        "druks.services.oauth._http",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(provider)),
    )
    monkeypatch.setattr(
        acme.Authentication,
        "sign_in",
        replace(acme.Authentication.sign_in, revocation_endpoint="https://acme.test/revoke"),
    )
    await connect_service(
        "acme", identity={"client_id": "id-1"}, secrets={"client_secret": "sec-1"}
    )
    me = await Account.get_or_create(druks_db, "op@example.com")
    with TestClient(configure_app_for_test(settings=make_settings(tmp_path))) as client:
        row = await VaultSecret.connect(
            db_session(),
            Audience.service("acme"),
            account_id=me.id,
            refresh_token="rt-1",
            scopes=[],
        )
        assert client.delete(f"/api/oauth/connections/{row.id}").status_code == 204

    # The provider hears of it from the queued task, after the Disconnect commits.
    assert revocations == []
    await post_revocation(row.id)
    assert revocations == [
        (
            "https://acme.test/revoke",
            {
                "token": "rt-1",
                "token_type_hint": "refresh_token",
                "client_id": "id-1",
                "client_secret": "sec-1",
            },
        )
    ]
    await forget_revocation(row.id)
    db_session().expunge_all()
    assert (await db_session().get(VaultSecret, row.id)).secrets == {}


async def test_a_replaced_client_ends_its_grants_with_the_client_that_made_them(
    tmp_path, acme, druks_db, monkeypatch
):
    monkeypatch.setattr(
        acme.Authentication,
        "sign_in",
        replace(acme.Authentication.sign_in, revocation_endpoint="https://acme.test/revoke"),
    )
    await connect_service(
        "acme", identity={"client_id": "id-1"}, secrets={"client_secret": "sec-1"}
    )
    row = await VaultSecret.connect(
        db_session(),
        Audience.service("acme"),
        account_id=None,
        refresh_token="rt-old",
        scopes=[],
    )

    with TestClient(configure_app_for_test(settings=make_settings(tmp_path))) as client:
        response = client.post(
            "/api/services/acme", json={"client_id": "id-2", "client_secret": "sec-2"}
        )
        assert response.status_code == 200

    db_session().expunge_all()
    revoked = await db_session().get(VaultSecret, row.id)
    assert revoked.secrets["revocation"]["client"]["client_id"] == "id-1"


async def test_replacing_the_client_credentials_revokes_its_connections(
    tmp_path, acme, druks_db, oauth_events
):
    row = await VaultSecret.connect(
        db_session(),
        Audience.service("acme"),
        account_id=None,
        refresh_token="rt-old",
        scopes=[],
    )

    with TestClient(configure_app_for_test(settings=make_settings(tmp_path))) as client:
        response = client.post(
            "/api/services/acme", json={"client_id": "id-2", "client_secret": "sec-2"}
        )
        assert response.status_code == 200

    # The new client can never refresh the old client's connections.
    db_session().expunge_all()
    assert not await VaultSecret.list_connections(db_session(), Audience.service("acme"))
    [revoked] = await VaultSecret.list_owned_by(db_session(), None)
    assert revoked.id == row.id
    assert revoked.revoked_reason == "client_replaced"
    assert "refresh_token" not in revoked.secrets
    assert oauth_events == [
        (
            "oauth.disconnected",
            {"provider": "acme", "connection_id": row.id, "account_id": None},
        )
    ]


async def test_a_paste_with_the_same_client_keeps_its_connections(tmp_path, acme, druks_db):
    await connect_service("acme", identity={"client_id": "id-1"}, secrets={"client_secret": "s"})
    row = await VaultSecret.connect(
        db_session(),
        Audience.service("acme"),
        account_id=None,
        refresh_token="rt-old",
        scopes=[],
    )

    with TestClient(configure_app_for_test(settings=make_settings(tmp_path))) as client:
        response = client.post(
            "/api/services/acme", json={"client_id": "id-1", "client_secret": "sec-2"}
        )
        assert response.status_code == 200

    # A person's sign-in belongs to the client, so a new secret keeps it.
    db_session().expunge_all()
    [kept] = await VaultSecret.list_connections(db_session(), Audience.service("acme"))
    assert (kept.id, kept.revoked_at) == (row.id, None)


@pytest.fixture
async def ledger_sign_in(declared_services, druks_db) -> VaultSecret:
    """Ana's sign-in through the card of Ledger, which names the organisation demo."""

    class Ledger(Service):
        class Authentication(auth.Authentication):
            sign_in = auth.SignIn(
                authorization_endpoint="https://ledger.test/authorize",
                token_endpoint="https://ledger.test/token",
            )

        class Settings(BaseModel):
            organisation: str
            # A field that came after the card was stored, so the card holds no region.
            region: str = "eu"

    await connect_service(
        "ledger",
        identity={"client_id": "id-1", "organisation": "demo"},
        secrets={"client_secret": "secret-1"},
    )
    # The operator who changes the card is the first account, and so an admin.
    await Account.get_or_create(druks_db, "op@example.com")
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    return await VaultSecret.connect(
        db_session(), Audience.service("ledger"), account_id=ana.id, refresh_token="rt", scopes=[]
    )


LEDGER_CARD = {"client_id": "id-1", "client_secret": "secret-1", "organisation": "demo"}
# Ana's sign-in reaches only the organisation that the card named when she signed in.
LEDGER_CARD_CHANGES = [
    pytest.param({"organisation": "acme"}, "card_changed", id="another organisation"),
    pytest.param({"client_id": "id-2"}, "client_replaced", id="another client"),
    pytest.param({"client_secret": "secret-2"}, "", id="a new secret"),
]


@pytest.mark.parametrize("change, reason", LEDGER_CARD_CHANGES)
async def test_a_paste_that_changes_a_plain_field_ends_the_sign_ins(
    tmp_path, ledger_sign_in, change, reason
):
    with TestClient(configure_app_for_test(settings=make_settings(tmp_path))) as client:
        response = client.post("/api/services/ledger", json=LEDGER_CARD | change)
        assert response.status_code == 200

    db_session().expunge_all()
    sign_in = await db_session().get(VaultSecret, ledger_sign_in.id)
    assert (sign_in.revoked_at is not None, sign_in.revoked_reason) == (bool(reason), reason)


@pytest.mark.parametrize("change, reason", LEDGER_CARD_CHANGES)
async def test_a_druks_toml_table_that_changes_a_plain_field_ends_the_sign_ins(
    tmp_path, ledger_sign_in, druks_db, change, reason
):
    configure_settings(make_settings(tmp_path, services={"ledger": LEDGER_CARD | change}))

    await Service.sync_configuration(druks_db)

    db_session().expunge_all()
    sign_in = await db_session().get(VaultSecret, ledger_sign_in.id)
    assert (sign_in.revoked_at is not None, sign_in.revoked_reason) == (bool(reason), reason)


async def test_a_person_sets_the_apps_that_run_on_a_sign_in_of_theirs(
    tmp_path, acme, druks_db, oauth_events
):
    me = await Account.get_or_create(druks_db, "op@example.com")
    other = await Account.get_or_create(druks_db, "other@example.com")
    with TestClient(configure_app_for_test(settings=make_settings(tmp_path))) as client:
        mine, theirs = [
            await VaultSecret.connect(
                db_session(),
                Audience.service("acme"),
                account_id=account.id,
                refresh_token="rt-1",
                scopes=[],
            )
            for account in (me, other)
        ]
        [service] = [e for e in client.get("/api/services").json() if e["slug"] == "acme"]
        assert service["signInApps"] == ["night_watch"]
        assert service["connections"][0]["apps"] == []

        allowed = client.put(
            f"/api/oauth/connections/{mine.id}/apps", json={"apps": ["night_watch"]}
        )

        assert (allowed.status_code, allowed.json()["apps"]) == (200, ["night_watch"])
        [listed] = client.get("/api/oauth/connections").json()
        assert listed["apps"] == ["night_watch"]
        # An app with no workflow on a sign-in of the service is no app of the list.
        refused = client.put(f"/api/oauth/connections/{mine.id}/apps", json={"apps": ["digest"]})
        assert refused.status_code == 422
        assert "one of these apps or Workflow files: night_watch." in refused.json()["detail"]
        body = {"apps": ["night_watch"]}
        assert client.put(f"/api/oauth/connections/{theirs.id}/apps", json=body).status_code == 404
    # Only a change of the list publishes it.
    assert oauth_events == [
        (
            "oauth.apps_changed",
            {
                "provider": "acme",
                "connection_id": mine.id,
                "account_id": me.id,
                "apps": ["night_watch"],
            },
        )
    ]


async def test_list_serves_the_connections_beside_the_declared_union(tmp_path, acme, druks_db):
    def entry(client, slug="acme"):
        return next(e for e in client.get("/api/services").json() if e["slug"] == slug)

    with TestClient(configure_app_for_test(settings=make_settings(tmp_path))) as client:
        assert entry(client, "github")["isOauth"] is True
        before = entry(client)
        assert before["isOauth"] is True
        assert before["connections"] == []
        assert before["scopes"] == ["openid", "posts.write", "profile.read"]
        assert before["identityScopes"] == ["openid"]
        assert before["usedBy"] == ["night_watch"]
        assert before["scopeApps"]["posts.write"] == ["night_watch"]
        assert before["methods"] == {"sign_in": ["client_id", "client_secret"]}
        assert before["callbackUrl"] is None
        assert before["logo"] is None
        assert client.get("/api/services/acme/logo").status_code == 404

        me = await Account.get_or_create(druks_db, "op@example.com")
        other = await Account.get_or_create(druks_db, "other@example.com")
        row = await VaultSecret.connect(
            db_session(),
            Audience.service("acme"),
            account_id=me.id,
            refresh_token="rt-1",
            scopes=["profile.read"],
        )
        await VaultSecret.connect(
            db_session(),
            Audience.service("acme"),
            account_id=other.id,
            refresh_token="rt-2",
            scopes=[],
        )
        current = entry(client)
        assert current["peopleCount"] == 2
        [connection] = current["connections"]
        assert connection["id"] == row.id
        assert connection["scopes"] == ["profile.read"]
        assert connection["identity"] == {}
        assert connection["connectedAt"]


async def test_next_lands_the_user_back_on_the_app_page(tmp_path, acme, druks_db):
    await connect_service(
        "acme", identity={"client_id": "id-1"}, secrets={"client_secret": "sec-1"}
    )
    settings = make_settings(tmp_path, urls={"endpoint": "https://druks.example"})
    with TestClient(configure_app_for_test(settings=settings)) as client:
        consent = client.get(
            "/api/oauth/acme/connect?next=/app/night_watch/accounts",
            follow_redirects=False,
        ).headers["location"]
        state = dict(parse_qsl(urlparse(consent).query))["state"]

        finish = client.get(
            "/api/oauth/callback", params={"state": state, "code": "c-1"}, follow_redirects=False
        )

        assert finish.status_code == 307
        assert finish.headers["location"] == "/app/night_watch/accounts"


async def test_next_rejects_anything_but_a_bare_path(tmp_path, acme, druks_db):
    await connect_service(
        "acme", identity={"client_id": "id-1"}, secrets={"client_secret": "sec-1"}
    )
    settings = make_settings(tmp_path, urls={"endpoint": "https://druks.example"})
    with TestClient(configure_app_for_test(settings=settings)) as client:
        for hostile in ("https://evil.test/x", "//evil.test/x", "/\\evil.test", "app/page"):
            response = client.get(
                "/api/oauth/acme/connect", params={"next": hostile}, follow_redirects=False
            )
            assert response.status_code == 422, hostile


def test_docs_of_each_service_names_a_heading_that_exists():
    root = Path(__file__).resolve().parents[2]
    links = {
        link
        for module in (root / "backend/druks").rglob("services.py")
        for link in re.findall(r'docs = "https://docs\.druks\.ai/(.+)"', module.read_text())
    }

    assert links
    for link in links:
        page, anchor = link.split("#")
        headings = re.findall(r"^#+ (.+)$", (root / f"docs/{page}.md").read_text(), re.MULTILINE)
        slugs = {re.sub(r"[^\w -]", "", heading.lower()).replace(" ", "-") for heading in headings}
        assert anchor in slugs, link


async def test_a_workflow_that_uses_a_secret_is_listed_on_the_service(
    manifests, declared_services, druks_client
):
    class Acme(Service):
        host = "api.acme.test"

        class Authentication(auth.Authentication):
            api_key = auth.ApiKey()

    (manifests / "report.yaml").write_text(
        """\
apiVersion: druks/v1
kind: Workflow
name: send-report
runs:
  onDemand: true
steps:
  - name: send
    secrets: [acme.api_key]
    run: "true"
"""
    )
    entries = (await druks_client.get("/api/services")).json()
    assert next(row for row in entries if row["slug"] == Acme.slug)["usedBy"] == ["send-report"]


async def test_a_paste_clears_the_webhook_and_key_warnings(acme, druks_client, druks_db):
    await mark_refusal(acme.slug)
    await mark_stopped(acme.slug, "Refused.", "the card before the paste")
    response = await druks_client.post("/api/services/acme", json=_CLIENT)
    assert response.status_code == 200
    entry = response.json()
    assert entry["isSetUp"]
    assert entry["savedSecrets"] == ["client_secret"]
    assert entry["webhookRefusedAt"] is None
    assert entry["stoppedAt"] is None
    assert entry["stoppedReason"] is None
    assert not await get_client().exists(f"{STOPPED_PREFIX}{acme.slug}")
    changed = await druks_client.post("/api/services/acme", json={"client_id": "another"})
    assert changed.status_code == 422


async def test_a_refused_consent_tells_the_page_that_waits(tmp_path, acme, druks_db, monkeypatch):
    await connect_service("acme", identity={"client_id": "id"}, secrets={"client_secret": "secret"})
    settings = make_settings(tmp_path, urls={"endpoint": "https://acme.test/site"})
    async with asgi_client(configure_app_for_test(settings=settings)) as client:
        start = await client.get("/api/oauth/acme/connect")
        query = dict(parse_qsl(urlparse(start.headers["location"]).query))
        refused = await client.get(
            "/api/oauth/callback", params={"state": query["state"], "error": "cancelled"}
        )
        assert refused.status_code == 400
        assert 'reason: "it refused the sign-in (cancelled)" })' in refused.text
        expired = await client.get(
            "/api/oauth/callback", params={"state": query["state"], "code": "used"}
        )
        assert expired.status_code == 400
        assert "BroadcastChannel" not in expired.text

        # A service that posts the code its own way raises without the flow.
        own = OauthExchangeError("acme", "the account has no page", context={})
        for answer, reason in (
            ({"return_value": httpx.Response(400)}, "code exchange failed: HTTP 400"),
            ({"side_effect": own}, "the account has no page"),
            # The exchange passes, and the grant then lacks what Druks needs.
            (
                {"return_value": httpx.Response(200, json={"access_token": "a"})},
                "the authorization server granted no refresh token; druks needs offline access",
            ),
        ):
            monkeypatch.setattr(acme.Authentication, "post_token", AsyncMock(**answer))
            consent = await client.get("/api/oauth/acme/connect")
            state = dict(parse_qsl(urlparse(consent.headers["location"]).query))["state"]
            failed = await client.get("/api/oauth/callback", params={"state": state, "code": "bad"})
            assert failed.status_code == 400
            assert f"<b>Acme</b> did not connect: {reason}." in failed.text
            assert f'postMessage({{ slug: "acme", reason: "{reason}" }})' in failed.text


async def test_a_key_without_a_client_and_the_grants_after_approval(
    declared_services, tmp_path, druks_db
):
    class Acme(Service):
        mcp_host = "mcp.acme.test"

        class Authentication(auth.Authentication):
            api_key = auth.ApiKey()
            oauth = auth.Oauth(
                authorization_endpoint="https://acme.test/start",
                token_endpoint="https://acme.test/token",
                identity_endpoint="https://acme.test/who",
                identity_key="sub",
            )

    await McpServer.create(druks_db, name="acme", url="https://mcp.acme.test", is_oauth=True)
    await druks_db.commit()
    settings = make_settings(tmp_path, urls={"endpoint": "https://acme.test"})
    async with asgi_client(configure_app_for_test(settings=settings)) as client:
        key = (await client.post("/api/services/acme", json={"api_key": "key"})).json()
        assert key["sharedMethods"] == ["api_key", "oauth"]
        assert key["connectedMethod"] == "api_key" and key["usesCompanyLogin"]
        assert key["installUrl"] is None
        for action in ("install", "connect"):
            response = await client.get(f"/api/oauth/acme/{action}")
            assert response.status_code == 409
        saved = (await client.post("/api/services/acme", json=_CLIENT)).json()
        assert saved["installUrl"] == "/api/oauth/acme/install"
        assert saved["callbackUrl"] == "https://acme.test/api/oauth/callback"
        await Acme.install(druks_db, {"access_token": "private"})
        grant = await Acme.get_grant()
        live = next(
            row for row in (await client.get("/api/services")).json() if row["slug"] == Acme.slug
        )
        assert live["connectedMethod"] == "oauth"
        assert live["grant"]["id"] == grant.id
        assert not live["peopleCount"] and not live["connections"]
        await grant.revoke("invalid_grant")
        ended = next(
            row for row in (await client.get("/api/services")).json() if row["slug"] == Acme.slug
        )
        assert not ended["connected"] and not ended["connectedMethod"]
        assert ended["grant"]["revokedReason"] == "invalid_grant"
        assert ended["grant"]["revokedAt"]


@pytest.mark.parametrize("reconnect", [True, False])
async def test_a_refused_refresh_notifies_only_the_owner_until_they_act(
    tmp_path, acme, druks_db, oauth_events, reconnect
):
    settings = make_settings(tmp_path, urls={"endpoint": "https://acme.test"})
    await connect_service("acme", identity={"client_id": "id"}, secrets={"client_secret": "secret"})
    async with asgi_client(configure_app_for_test(settings=settings)) as client:
        me = await Account.get_or_create(druks_db, "op@example.com")
        row = await VaultSecret.connect(
            druks_db,
            Audience.service("acme"),
            account_id=me.id,
            refresh_token="token",
            scopes=[],
            identity={"email": "sam@acme.test"},
        )
        await druks_db.commit()
        refused = AsyncMock(return_value=httpx.Response(400, json={"error": "invalid_grant"}))
        oauth = OauthClient(provider="acme", post_token=refused)
        with pytest.raises(OauthRefreshError):
            await oauth._refresh(druks_db, row, ())
        await druks_db.refresh(row)
        stamp = row.revoked_at
        assert stamp and row.revoked_reason == "invalid_grant"
        [notice] = await druks_db.scalars(Notification.select_open_notices(me))
        assert notice.subscription_id == row.id
        assert notice.reason == "service.signed_out"
        assert "sam@acme.test" in notice.body
        assert notice.deep_link == "https://acme.test/settings/connections?service=acme"
        if reconnect:
            consent = await client.get(f"/api/oauth/acme/connect?connection={row.id}")
            state = dict(parse_qsl(urlparse(consent.headers["location"]).query))["state"]
            response = await client.get(
                "/api/oauth/callback", params={"state": state, "code": "ok"}
            )
            assert response.status_code == 200
        else:
            response = await client.delete(f"/api/oauth/connections/{row.id}")
            assert response.status_code == 204
            await druks_db.refresh(row)
            assert row.revoked_at == stamp and row.revoked_reason == "user"
        assert not await druks_db.scalar(Notification.select_open_notices(me))


async def test_daily_check_keeps_a_refusal_until_the_provider_accepts_the_key(
    declared_services, druks_db, monkeypatch, druks_client
):
    class Acme(Service):
        class Authentication(auth.Authentication):
            api_key = auth.ApiKey()

        class Settings(BaseModel):
            workspace: str

    row = await connect_service(
        "acme", identity={"workspace": "office", "proved": "name"}, secrets={"api_key": "private"}
    )
    card = {"acme": row}
    verify = AsyncMock(side_effect=ServiceStoppedError("sensitive provider details"))
    monkeypatch.setattr(Acme, "verify", classmethod(verify))
    await tasks.check_service_access._function()
    settings = verify.await_args.args[1]
    assert settings.workspace == "office"
    assert settings.api_key.get_secret_value() == "private"
    entry = next(
        row for row in (await druks_client.get("/api/services")).json() if row["slug"] == "acme"
    )
    assert entry["connected"] and entry["stoppedAt"]
    assert entry["stoppedReason"] == "Acme refused the key."
    previous = await list_warnings(card)
    # The page says when the provider first refused the key.
    await tasks.check_service_access._function()
    assert await list_warnings(card) == previous
    verify.side_effect = httpx.ConnectError("unreachable")
    await tasks.check_service_access._function()
    assert await list_warnings(card) == previous
    verify.side_effect = None
    verify.return_value = {}
    await tasks.check_service_access._function()
    assert "stopped_at" not in (await list_warnings(card))["acme"]


@pytest.mark.parametrize("status", [401, 403, 408, 429, 503])
async def test_only_a_401_means_the_key_stopped(status, monkeypatch):
    client = ServiceClient()
    client.name = "Acme"
    client.error = MissingSecretError
    client.headers = {}
    client.url = "https://acme.test"
    monkeypatch.setattr(
        httpx.AsyncHTTPTransport,
        "handle_async_request",
        AsyncMock(return_value=httpx.Response(status)),
    )
    with pytest.raises(ServiceConnectError) as caught, client.connecting():
        await client.send("GET", "/")
    assert (type(caught.value) is ServiceStoppedError) == (status == 401)


@pytest.mark.parametrize("path", [".example.com/", "@example.com/", ":8443/"])
async def test_a_path_cannot_send_the_key_to_another_address(path, monkeypatch):
    client = ServiceClient()
    client.name = "Acme"
    client.headers = {"X-Key": "secret"}
    client.url = "https://acme.test"
    send = AsyncMock(return_value=httpx.Response(200))
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)

    with pytest.raises(ServiceAddressError, match="does not lead to https://acme.test"):
        await client.request("GET", path)

    assert not send.called
    # A client can send to its own URL with no path.
    await client.send("GET", "")


async def test_a_removed_github_app_updates_the_card(druks_db, monkeypatch, tmp_path):
    row = await connect_service(
        "github",
        identity={"app_id": "123", "client_id": "id", "slug": "acme", "installations": ["acme"]},
        secrets={"private_key": _PEM, "client_secret": "secret"},
    )
    _mock_authenticated_app(monkeypatch)
    events = GitHubEvents(request=None, kwargs={}, settings=make_settings(tmp_path))
    await events.on_installation_deleted()
    assert row.identity["installations"] == []
