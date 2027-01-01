import json
import logging
import traceback
from unittest.mock import AsyncMock

import httpx
import pytest
from conftest import bind_ambient_session, connect_service, snapshot_webhooks
from druks.accounts.models import Account
from druks.chat.channels.whatsapp.services import Waha
from druks.manifests.events import list_events
from druks.manifests.folder import ManifestFile
from druks.manifests.spec import Watcher
from druks.mcp.models import McpServer
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.services import Service, auth
from druks.services.exceptions import ServiceConnectError, ServiceManagedError
from druks.services.sign_ins import list_sign_ins
from druks.settings import Settings, configure_settings
from druks.testing import asgi_client, configure_app_for_test
from druks.webhooks import Webhook
from pydantic import BaseModel, field_validator
from sqlalchemy import select

INSTANCE_ID = "6f2c1c1e-9b8e-4b65-9d3c-7a2b1f4e8d10"
MANAGER = f"""[manager]
name = "Druks Cloud"
jwks_url = "https://portal.test/.well-known/jwks.json"
issuer = "https://portal.test"
audience = "{INSTANCE_ID}"
services = ["github"]
"""


@pytest.fixture
def declared_webhooks():
    restore = snapshot_webhooks()
    yield
    restore()


@pytest.fixture
def acme(declared_services):
    class Acme(Service):
        class Authentication(auth.Authentication):
            api_key = auth.ApiKey()

        class Settings(BaseModel):
            url: str

            @field_validator("url")
            @classmethod
            def valid_url(cls, value):
                if value == "invalid-secret":
                    raise ValueError(f"Rejected {value}")
                return value

    return Acme


@pytest.fixture
def ledger(declared_services):
    class Ledger(Service):
        host = "api.ledger.test"
        mcp_host = "mcp.ledger.test"

        class Authentication(auth.Authentication):
            api_key = auth.ApiKey()
            sign_in = auth.SignIn(
                authorization_endpoint="https://ledger.test/authorize",
                token_endpoint="https://ledger.test/token",
                identity_endpoint="https://ledger.test/me",
                identity_key="sub",
            )

    return Ledger


@pytest.fixture
def configuration(tmp_path, monkeypatch):
    path = tmp_path / "druks.toml"
    path.write_text("")
    monkeypatch.setenv("DRUKS_CONFIG", str(path))
    return path


@pytest.fixture
def secrets(tmp_path, monkeypatch):
    path = tmp_path / "secrets"
    path.mkdir()
    monkeypatch.setenv("DRUKS_SECRETS_DIR", str(path))
    return path


async def test_the_card_offers_sign_ins_only_while_it_holds_a_client(ledger, druks_db):
    bind_ambient_session(druks_db)
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    assert not await ledger.has_sign_in(druks_db)
    await ledger.connect({"api_key": "key"})
    assert await ledger.has_login(druks_db)
    assert not await ledger.has_sign_in(druks_db)
    assert not await list_sign_ins(druks_db, owner, [ledger.slug])

    await ledger.connect({"client_id": "id", "client_secret": "secret"})
    assert await ledger.has_sign_in(druks_db)
    assert not await ledger.has_login(druks_db)
    [sign_in] = await list_sign_ins(druks_db, owner, [ledger.slug])
    assert not sign_in["connected"]

    await ledger.disconnect(druks_db)
    assert not await ledger.has_sign_in(druks_db)


@pytest.mark.parametrize(
    "paste", [{}, {"api_key": "key", "client_id": "id", "client_secret": "secret"}]
)
async def test_the_card_refuses_both_methods_and_neither(ledger, paste):
    with pytest.raises(ServiceConnectError, match="API key or a sign-in client"):
        await ledger.connect(paste)


async def test_a_pasted_client_replaces_the_key_on_the_connections_page(ledger, druks_client):
    key = (await druks_client.post("/api/services/ledger", json={"api_key": "key"})).json()
    assert key["connectedMethod"] == "api_key"
    assert key["sharedMethods"] == ["api_key"]
    assert not key["isOauth"]

    response = await druks_client.post(
        "/api/services/ledger", json={"client_id": "id", "client_secret": "secret"}
    )
    client = response.json()
    assert client["connected"] and client["isOauth"]
    assert client["connectedMethod"] == "sign_in"
    assert not client["sharedMethods"]
    assert client["savedSecrets"] == ["client_secret"]


async def test_a_pasted_key_replaces_the_client_and_signs_each_person_out(ledger, druks_db):
    bind_ambient_session(druks_db)
    await ledger.connect({"client_id": "id", "client_secret": "secret"})
    sign_ins = []
    for username in ("ana@example.com", "bo@example.com"):
        owner = await Account.get_or_create(druks_db, username)
        sign_in = await VaultSecret.connect(
            druks_db,
            Audience.service(ledger.slug),
            account_id=owner.id,
            refresh_token="token",
            scopes=[],
        )
        sign_ins.append(sign_in)

    card = await ledger.connect({"api_key": "key"})
    assert not card.identity
    assert card.secrets == {"api_key": "key"}
    for sign_in in sign_ins:
        assert not sign_in.is_live
        assert sign_in.revoked_reason == "client_replaced"


async def test_the_daily_check_verifies_only_the_key(ledger, monkeypatch):
    card = await ledger.connect({"client_id": "id", "client_secret": "secret"})
    verify = AsyncMock(return_value={})
    monkeypatch.setattr(ledger, "verify", classmethod(verify))
    await ledger.check_access(card)
    verify.assert_not_awaited()
    card = await ledger.connect({"api_key": "key"})
    verify.reset_mock()
    await ledger.check_access(card)
    verify.assert_awaited_once()


async def test_mcp_uses_personal_sign_ins_only_with_a_client(ledger, druks_db):
    bind_ambient_session(druks_db)
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    await McpServer.create(druks_db, name="ledger", url="https://mcp.ledger.test", is_oauth=True)
    await ledger.connect({"api_key": "key"})
    assert not (await McpServer.get_access(druks_db, "ledger", owner.id)).uses_service_sign_in
    await ledger.connect({"client_id": "id", "client_secret": "secret"})
    assert (await McpServer.get_access(druks_db, "ledger", owner.id)).uses_service_sign_in


async def test_the_editor_offers_a_sign_in_for_an_event_only_with_a_client(ledger, druks_db):
    bind_ambient_session(druks_db)
    watcher = Watcher.model_validate(
        {
            "apiVersion": "druks/v1",
            "kind": "Watcher",
            "name": "new-entries",
            "watches": ledger.slug,
            "runs": {"onSchedule": "0 * * * *"},
            "emits": {"name": "ledger.new_entry"},
            "call": "ledger.list_entries",
        }
    )
    files = [ManifestFile(manifest=watcher)]
    await ledger.connect({"api_key": "key"})
    assert not (await list_events(druks_db, files))["ledger.new_entry"].sign_in
    await ledger.connect({"client_id": "id", "client_secret": "secret"})
    assert (await list_events(druks_db, files))["ledger.new_entry"].sign_in.slug == ledger.slug


async def test_sync_discards_the_facts_of_the_other_method(
    ledger, configuration, secrets, druks_db
):
    bind_ambient_session(druks_db)
    await connect_service(ledger.slug, identity={"workspace": "team"}, secrets={"api_key": "key"})
    configuration.write_text('[services.ledger]\nclient_id = "client"')
    secret = secrets / "services.ledger.client_secret"
    secret.write_text("client-secret")
    configure_settings(Settings())
    await Service.sync_configuration(druks_db)
    card = await ledger.get()
    assert card.identity == {"client_id": "client"}
    assert card.secrets == {"client_secret": "client-secret"}

    configuration.write_text("[services.ledger]\n")
    secret.unlink()
    (secrets / "services.ledger.api_key").write_text("new-key")
    configure_settings(Settings())
    await Service.sync_configuration(druks_db)
    card = await ledger.get()
    assert not card.identity
    assert card.secrets == {"api_key": "new-key"}


async def test_sync_requires_the_client_secret_only_without_a_manager(
    ledger, configuration, secrets, druks_db
):
    bind_ambient_session(druks_db)
    entry = '[services.ledger]\nclient_id = "client"\nurl = "https://manager.test/ledger"'
    configuration.write_text(entry)
    configure_settings(Settings())
    with pytest.raises(ServiceConnectError, match="client secret"):
        await Service.sync_configuration(druks_db)

    configuration.write_text(MANAGER + entry)
    (secrets / "manager.token").write_text("manager-secret")
    settings = Settings()
    settings.manager.services = [ledger.slug]
    configure_settings(settings)
    await Service.sync_configuration(druks_db)
    assert await ledger.has_sign_in(druks_db)
    client = await ledger.get_oauth_client()
    assert client.token_endpoint == "https://manager.test/ledger/oauth/token"


def test_service_entry_takes_its_secrets_from_files(configuration, secrets):
    configuration.write_text('[services.acme]\nurl = "https://acme.test"\n')
    (secrets / "services.acme.api_key").write_text("acme-secret")
    (secrets / "services.other.key").write_text("unused-secret")

    settings = Settings()

    assert settings.services == {"acme": {"url": "https://acme.test", "api_key": "acme-secret"}}
    assert "acme-secret" not in repr(settings)
    assert "acme-secret" not in settings.model_dump_json()


def test_manager_takes_its_token_from_one_file(configuration, secrets):
    configuration.write_text(MANAGER)
    (secrets / "manager.token").write_text("manager-secret")

    settings = Settings()

    assert settings.manager.name == "Druks Cloud"
    assert settings.manager.issuer == "https://portal.test"
    assert settings.manager.audience == INSTANCE_ID
    assert settings.manager.services == ["github"]
    assert settings.manager.token.get_secret_value() == "manager-secret"
    assert "manager-secret" not in repr(settings)
    assert "manager-secret" not in settings.model_dump_json()


@pytest.mark.parametrize(
    "body, message",
    [
        (MANAGER + 'token = "manager-secret"', "manager.token is a secret"),
        ('[manager]\nname = "Druks Cloud"', "manager.jwks_url, manager.issuer"),
        (MANAGER, "manager.token"),
        ('managed_by = "Druks Cloud"', "managed_by is now the"),
    ],
)
def test_an_incomplete_manager_refuses_to_start(configuration, secrets, body, message):
    configuration.write_text(body)

    with pytest.raises(ValueError, match=message) as error:
        Settings()

    assert "manager-secret" not in str(error.value)


async def test_a_managed_service_that_no_app_declares_is_ignored(configuration, secrets, druks_db):
    configuration.write_text(
        MANAGER.replace('["github"]', '["unknown"]')
        + '\n[services.unknown]\nurl = "https://unknown.test"\n'
    )
    (secrets / "manager.token").write_text("manager-secret")

    configure_settings(Settings())
    await Service.sync_configuration(druks_db)

    audience = Audience.service("unknown")
    assert not await druks_db.scalar(select(VaultSecret).where(VaultSecret.audience == audience))


async def test_a_configured_service_keeps_its_own_verifier_and_oauth_client(
    declared_services, declared_webhooks, configuration, secrets, druks_db, tmp_path
):
    class Acme(Service):
        class Authentication(auth.Authentication):
            oauth = auth.Oauth(
                authorization_endpoint="https://acme.test/authorize",
                token_endpoint="https://acme.test/token",
            )

    class AcmeEvents(Webhook):
        provider = "acme"
        category = "events"

        async def request_is_authentic(self) -> bool:
            return self.request.headers.get("x-acme-signature") == "acme-signed"

        def get_action(self) -> str:
            return "ping"

    configuration.write_text(MANAGER + '[services.acme]\nclient_id = "id-1"')
    (secrets / "manager.token").write_text("manager-secret")
    (secrets / "services.acme.client_secret").write_text("acme-secret")
    configure_settings(Settings())
    bind_ambient_session(druks_db)
    await Service.sync_configuration(druks_db)

    client = await Acme.get_oauth_client()
    assert client.token_endpoint == "https://acme.test/token"
    assert client.client_secret == "acme-secret"
    assert not client.token_headers

    api = configure_app_for_test(settings=Settings(data_dir=tmp_path))
    async with asgi_client(api) as http:
        refused = await http.post("/_external/acme/events/", content=b"{}")
        accepted = await http.post(
            "/_external/acme/events/", content=b"{}", headers={"X-Acme-Signature": "acme-signed"}
        )
    assert refused.status_code == 401
    assert accepted.json() == {"accepted": True, "handled": False}


async def test_an_undeclared_service_table_is_skipped_without_its_values(
    acme, configuration, secrets, druks_db, caplog
):
    configuration.write_text('[services.unknown]\nurl = "sensitive-value"')
    configure_settings(Settings())
    with caplog.at_level(logging.INFO, logger="druks.services.base"):
        await Service.sync_configuration(druks_db)
    assert "Druks ignores [services.unknown]." in caplog.text
    assert "sensitive-value" not in caplog.text


@pytest.mark.parametrize(
    "body, secret, message",
    [
        ('[services.acme]\nurl = "invalid-secret"', "safe-key", "services.acme.url"),
        ('[services.acme]\nurl = ["sensitive-value"]', "safe-key", "services.acme.url"),
        ("[services.acme]", "safe-key", "services.acme.url"),
    ],
)
async def test_invalid_service_entry_stops_the_sync_without_its_values(
    acme, configuration, secrets, druks_db, caplog, body, secret, message
):
    configuration.write_text(body)
    (secrets / "services.acme.api_key").write_text(secret)
    configure_settings(Settings())
    with pytest.raises(ServiceConnectError, match=message) as error:
        await Service.sync_configuration(druks_db)
    output = "".join(traceback.format_exception(error.value)) + caplog.text
    assert "invalid-secret" not in output
    assert "sensitive-value" not in output


async def test_sync_keeps_the_vault_id_and_replaces_credentials(
    acme, configuration, secrets, druks_db
):
    bind_ambient_session(druks_db)
    original = await connect_service(
        "acme", identity={"url": "https://old.test"}, secrets={"api_key": "old-key"}
    )
    original_id = original.id
    configuration.write_text('[services.acme]\nurl = "https://acme.test"')
    (secrets / "services.acme.api_key").write_text("configured-key")
    configure_settings(Settings())
    for _ in range(2):
        await Service.sync_configuration(druks_db)
        row = await acme.get()
        assert row.id == original_id
        assert row.identity == {"url": "https://acme.test"}
        assert row.secrets == {"api_key": "configured-key"}
        assert await row.issue_token((), name="acme_key") == ("configured-key", None)

    (secrets / "services.acme.api_key").write_text("rotated-key")
    configure_settings(Settings())
    await Service.sync_configuration(druks_db)
    assert (await acme.get()).id == original_id
    assert (await acme.get()).secrets == {"api_key": "rotated-key"}
    rows = list(
        await druks_db.scalars(
            select(VaultSecret).where(VaultSecret.audience == Audience.service("acme"))
        )
    )
    assert len(rows) == 1

    configuration.write_text("")
    configure_settings(Settings())
    await Service.sync_configuration(druks_db)
    assert (await acme.get()).secrets == {"api_key": "rotated-key"}
    pasted = await acme.connect({"url": "https://self-hosted.test", "api_key": "pasted-key"})
    assert pasted.id == original_id


async def test_sync_keeps_the_facts_the_card_learned(acme, configuration, secrets, druks_db):
    bind_ambient_session(druks_db)
    configuration.write_text('[services.acme]\nurl = "https://acme.test"')
    (secrets / "services.acme.api_key").write_text("configured-key")
    configure_settings(Settings())
    await Service.sync_configuration(druks_db)
    card = await acme.get()
    card.identity = {**card.identity, "installations": ["acme", "paulo"]}
    await druks_db.flush()

    configuration.write_text('[services.acme]\nurl = "https://moved.test"')
    configure_settings(Settings())
    await Service.sync_configuration(druks_db)

    assert (await acme.get()).identity == {
        "url": "https://moved.test",
        "installations": ["acme", "paulo"],
    }


async def test_managed_card_is_read_only(acme, configuration, secrets, druks_db, tmp_path, caplog):
    configuration.write_text(MANAGER + '[services.acme]\nurl = "https://acme.test"')
    (secrets / "manager.token").write_text("manager-secret")
    (secrets / "services.acme.api_key").write_text("configured-key")
    settings = Settings(data_dir=tmp_path)
    configure_settings(settings)
    bind_ambient_session(druks_db)
    await Service.sync_configuration(druks_db)
    api = configure_app_for_test(settings=settings)
    async with asgi_client(api) as client:
        response = await client.get("/api/services")
        [card] = [card for card in response.json() if card["slug"] == "acme"]
        assert card["connected"] and card["managed"]
        assert card["managedBy"] == "Druks Cloud"
        assert card["facts"] == {"url": "https://acme.test"}
        assert "configured-key" not in response.text
        for method, kwargs in (
            ("POST", {"json": {"url": "https://changed.test", "api_key": "other-key"}}),
            ("DELETE", {}),
        ):
            response = await client.request(method, "/api/services/acme", **kwargs)
            assert response.status_code == 409
            assert "configured-key" not in response.text
    with pytest.raises(ServiceManagedError):
        await acme.connect({"url": "https://changed.test", "api_key": "other-key"})
    assert (await acme.get()).secrets == {"api_key": "configured-key"}
    assert "configured-key" not in caplog.text


async def test_waha_link_uses_the_synced_card_and_keeps_the_session_key(
    configuration, secrets, monkeypatch, druks_db, caplog
):
    configuration.write_text(
        '[urls]\nendpoint = "https://instance.test"\n[services.waha]\nurl = "http://cloud.test/_instance/123/waha"'
    )
    (secrets / "services.waha.api_key").write_text("instance-key")
    configure_settings(Settings())
    bind_ambient_session(druks_db)
    await Service.sync_configuration(druks_db)
    owner = await Account.get_or_create(druks_db, "operator@example.com")
    requests = []
    send = httpx.AsyncClient.send

    async def waha_send(client, request, **kwargs):
        if request.url.host == "cloud.test":
            requests.append(request)
            body = {}
            if request.url.path.endswith("/api/sessions"):
                body = {"name": "123-session"}
            elif request.url.path.endswith("/api/keys"):
                body = {"id": "key-id", "key": "session-key"}
            return httpx.Response(200, request=request, json=body)
        return await send(client, request, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "send", waha_send)
    connection = await Waha.link(druks_db, owner, identity={})

    assert [request.method for request in requests] == ["POST", "POST", "PUT"]
    assert [request.headers["X-Api-Key"] for request in requests] == [
        "instance-key",
        "instance-key",
        "session-key",
    ]
    assert connection.secrets["key"] == "session-key"
    assert all(request.url.path.startswith("/_instance/123/waha/") for request in requests)
    assert (
        json.loads(requests[2].content)["config"]["webhooks"][0]["hmac"]["key"]
        == connection.secrets["webhook_secret"]
    )
    assert not any(
        secret in caplog.text
        for secret in ("instance-key", "session-key", connection.secrets["webhook_secret"])
    )
