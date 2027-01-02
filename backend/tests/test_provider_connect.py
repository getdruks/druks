import base64
import inspect
import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, call
from urllib.parse import parse_qs, urlsplit

import druks.redis
import httpx
import pytest
from conftest import (
    IDENTITY_HEADER,
    header_app,
    read_model_card,
)
from druks.accounts.models import Account
from druks.chat import workflows
from druks.chat.app import Chat
from druks.chat.constants import MODEL_MESSAGE
from druks.chat.models import Conversation
from druks.chat.service import deliver
from druks.chat.workflows import wait_for_sign_in
from druks.harnesses import providers as pbase
from druks.harnesses.connections import connect_subscription, connect_token, set_shared_defaults
from druks.harnesses.constants import LOGIN, SETUP_TOKEN
from druks.harnesses.datastructures import CompletedConnect
from druks.harnesses.exceptions import ConnectError
from druks.harnesses.models import ProviderCatalog
from druks.harnesses.providers import AnthropicProvider, OpenAiProvider
from druks.secrets.datastructures import Audience
from druks.secrets.enums import SecretKind
from druks.secrets.models import VaultSecret
from druks.testing import asgi_client, make_settings
from druks.user_settings.models import InstallationSettings, SettingsOverride

_LOGINS = {
    "anthropic": {"claudeAiOauth": {"accessToken": "x"}},
    "openai": {"tokens": {"access_token": "x"}},
}


def _jwt(claims: dict) -> str:
    header = base64.urlsafe_b64encode(b'{"alg":"none"}').rstrip(b"=").decode()
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    return f"{header}.{payload}.sig"


def _resp(status: int, body: object) -> httpx.Response:
    text = body if isinstance(body, str) else json.dumps(body)
    return httpx.Response(status, text=text, request=httpx.Request("POST", "https://x"))


def _mock_post(monkeypatch, *responses):
    calls = []

    async def fake_post(self, url, *, json=None, data=None, **_kwargs):
        calls.append({"url": url, "json": json, "data": data})
        # The last response answers every later call.
        return responses[min(len(calls), len(responses)) - 1]

    monkeypatch.setattr(pbase.httpx.AsyncClient, "post", fake_post)
    return calls


async def _pending(flow_id: str) -> dict | None:
    raw = await druks.redis.get_client().get(f"druks:harness:connect:pending:{flow_id}")
    return json.loads(raw) if raw else None


_CLAUDE_GRANT = {
    "access_token": "AT",
    "refresh_token": "RT",
    "expires_in": 28800,
    "refresh_token_expires_in": 2396257,
    "scope": "user:profile user:inference",
    "account": {"email_address": "me@example.com"},
}


async def test_claude_connect_start_builds_url_and_stashes_pending(druks_db):
    challenge = await AnthropicProvider.start_connection(account_id="acct-1")
    url, flow_id = challenge["authorize_url"], challenge["connection_id"]
    assert url.startswith("https://claude.ai/oauth/authorize?")
    assert "code=true" in url
    assert "code_challenge_method=S256" in url
    assert "client_id=9d1c250a-e61b-44d9-88ed-5944d1962f5e" in url

    pending = await _pending(flow_id)
    assert pending["state"] == pending["verifier"]  # claude echoes the verifier as state


async def test_connect_start_binds_the_operator_account(druks_db):
    flow_id = (await AnthropicProvider.start_connection(account_id="acct-1"))["connection_id"]
    pending = await _pending(flow_id)
    assert pending["account_id"] == "acct-1"


async def test_claude_connect_complete_returns_the_exchange(monkeypatch, druks_db):
    flow_id = (await AnthropicProvider.start_connection(account_id="acct-1"))["connection_id"]
    calls = _mock_post(monkeypatch, _resp(200, _CLAUDE_GRANT))
    completed = await AnthropicProvider.complete_connection(flow_id=flow_id, pasted="thecode")

    block = completed.payload["claudeAiOauth"]
    assert block["accessToken"] == "AT"
    assert block["refreshToken"] == "RT"
    assert block["scopes"] == ["user:profile", "user:inference"]
    assert completed.provider_email == "me@example.com"
    assert completed.expires_at
    lifetime = completed.refresh_token_expires_at - datetime.now(UTC)
    assert timedelta(days=27) < lifetime < timedelta(days=28)
    # The account the flow was started under rides along for resolution.
    assert completed.account_id == "acct-1"
    # Claude exchanges JSON with the code + state echoed in the body.
    assert calls[0]["json"]["code"] == "thecode"
    assert "state" in calls[0]["json"]
    # Single-use: the pending state is gone.
    assert not await _pending(flow_id)


async def test_concurrent_connect_flows_do_not_clobber_each_other(monkeypatch, druks_db):
    # Two people connect the same provider at once: distinct flow ids, both
    # pendings live, and completing one leaves the other completable.
    first_flow = (await AnthropicProvider.start_connection(account_id="acct-1"))["connection_id"]
    second_flow = (await AnthropicProvider.start_connection(account_id="acct-2"))["connection_id"]
    assert first_flow != second_flow

    _mock_post(monkeypatch, _resp(200, _CLAUDE_GRANT))
    first = await AnthropicProvider.complete_connection(flow_id=first_flow, pasted="code-1")
    assert await _pending(second_flow)

    second_grant = dict(_CLAUDE_GRANT, account={"email_address": "other@example.com"})
    _mock_post(monkeypatch, _resp(200, second_grant))
    second = await AnthropicProvider.complete_connection(flow_id=second_flow, pasted="code-2")

    assert first.provider_email == "me@example.com"
    assert second.provider_email == "other@example.com"


async def test_connect_complete_without_provider_email_raises(monkeypatch, druks_db):
    flow_id = (await AnthropicProvider.start_connection(account_id="acct-1"))["connection_id"]
    grant = dict(_CLAUDE_GRANT, account={})
    _mock_post(monkeypatch, _resp(200, grant))
    with pytest.raises(ConnectError, match="no account email"):
        await AnthropicProvider.complete_connection(flow_id=flow_id, pasted="thecode")


_DEVICE_CODE = {"device_auth_id": "device-1", "user_code": "ABCD-EFGH", "interval": "5"}


async def test_codex_connect_start_requests_a_device_code(monkeypatch, druks_db):
    calls = _mock_post(monkeypatch, _resp(200, _DEVICE_CODE))
    challenge = await OpenAiProvider.start_connection(account_id="acct-1")

    assert calls[0]["json"] == {"client_id": OpenAiProvider._CLIENT_ID}
    assert challenge == {
        "method": "device",
        "connection_id": challenge["connection_id"],
        "authorize_url": "https://auth.openai.com/codex/device",
        "user_code": "ABCD-EFGH",
        "poll_interval": 5,
    }
    assert await _pending(challenge["connection_id"]) == {
        "device_auth_id": "device-1",
        "user_code": "ABCD-EFGH",
        "account_id": "acct-1",
    }


@pytest.mark.parametrize("status", [403, 404])
async def test_codex_connect_check_waits_for_approval(monkeypatch, druks_db, status):
    _mock_post(monkeypatch, _resp(200, _DEVICE_CODE), _resp(status, ""))
    flow_id = (await OpenAiProvider.start_connection(account_id="acct-1"))["connection_id"]

    assert not await OpenAiProvider.check_connection(flow_id=flow_id)
    assert await _pending(flow_id)


async def test_codex_connect_check_exchanges_the_approved_code(monkeypatch, druks_db):
    access = _jwt(
        {
            "https://api.openai.com/auth": {"chatgpt_account_id": "acc-9"},
            "https://api.openai.com/profile": {"email": "c@example.com"},
            "exp": int((datetime.now(UTC) + timedelta(days=10)).timestamp()),
        }
    )
    calls = _mock_post(
        monkeypatch,
        _resp(200, _DEVICE_CODE),
        _resp(200, {"authorization_code": "thecode", "code_verifier": "theverifier"}),
        _resp(200, {"access_token": access, "refresh_token": "RT", "id_token": "ID"}),
    )
    flow_id = (await OpenAiProvider.start_connection(account_id="acct-1"))["connection_id"]
    completed = await OpenAiProvider.check_connection(flow_id=flow_id)

    assert calls[1]["json"] == {"device_auth_id": "device-1", "user_code": "ABCD-EFGH"}
    assert completed.payload["tokens"]["account_id"] == "acc-9"
    assert completed.payload["tokens"]["id_token"] == "ID"
    assert completed.provider_email == "c@example.com"
    assert completed.account_id == "acct-1"
    # Codex exchanges form-encoded, with the verifier OpenAI returned.
    assert calls[2]["data"]["code"] == "thecode"
    assert calls[2]["data"]["code_verifier"] == "theverifier"
    assert calls[2]["data"]["redirect_uri"] == "https://auth.openai.com/deviceauth/callback"
    # The attempt is single-use.
    assert not await _pending(flow_id)


async def test_codex_connect_check_rejected_device_code_raises(monkeypatch, druks_db):
    _mock_post(monkeypatch, _resp(200, _DEVICE_CODE), _resp(400, "expired"))
    flow_id = (await OpenAiProvider.start_connection(account_id="acct-1"))["connection_id"]
    with pytest.raises(ConnectError, match="HTTP 400"):
        await OpenAiProvider.check_connection(flow_id=flow_id)


async def test_codex_connect_check_without_pending_raises(druks_db):
    with pytest.raises(ConnectError, match="expired"):
        await OpenAiProvider.check_connection(flow_id="not-a-flow")


async def test_connect_complete_unreadable_provider_json_raises_connect_error(
    monkeypatch, druks_db
):
    flow_id = (await AnthropicProvider.start_connection(account_id="acct-1"))["connection_id"]
    _mock_post(monkeypatch, _resp(200, "not json"))

    with pytest.raises(ConnectError) as error:
        await AnthropicProvider.complete_connection(flow_id=flow_id, pasted="code")

    assert "unreadable response" in str(error.value)


async def test_connect_complete_without_pending_raises(druks_db):
    with pytest.raises(ConnectError):
        await AnthropicProvider.complete_connection(flow_id="not-a-flow", pasted="code")


async def test_connect_complete_state_mismatch_raises(druks_db):
    flow_id = (await AnthropicProvider.start_connection(account_id="acct-1"))["connection_id"]
    with pytest.raises(ConnectError):
        await AnthropicProvider.complete_connection(flow_id=flow_id, pasted="code#not-the-state")


async def test_connect_complete_provider_error_clears_pending(monkeypatch, druks_db):
    flow_id = (await AnthropicProvider.start_connection(account_id="acct-1"))["connection_id"]
    _mock_post(monkeypatch, _resp(400, "invalid_grant: code expired"))
    with pytest.raises(ConnectError) as error:
        await AnthropicProvider.complete_connection(flow_id=flow_id, pasted="code")
    assert "invalid_grant" in str(error.value)
    # Failure is single-use too — a retry must re-start.
    assert not await _pending(flow_id)


async def test_sign_in_with_claude_connects_with_the_code_that_claude_ai_shows(
    tmp_path, monkeypatch, druks_db
):
    async def exchange(cls, *, code, verifier):
        if code == "spent":
            raise ConnectError("The provider rejected the connect: invalid_grant")
        return {"claudeAiOauth": {"accessToken": code, "scopes": ["user:inference"]}}, "a@b.c", None

    monkeypatch.setattr(AnthropicProvider, "exchange", classmethod(exchange))
    monkeypatch.setattr(AnthropicProvider, "refresh_catalog", AsyncMock())
    start_workflow = AsyncMock()
    monkeypatch.setattr("druks.durable.engine.start_workflow", start_workflow)
    headers = {IDENTITY_HEADER: "me@example.com"}
    code_path = "/api/apps/chat/onboarding/model/sign-ins/anthropic/code"
    async with asgi_client(header_app(tmp_path)) as client:
        # A member's connect leaves the shared defaults as they are.
        await client.get("/api/auth/me", headers={IDENTITY_HEADER: "admin@example.com"})
        opened = await client.get(
            "/api/apps/chat/onboarding/model/sign-ins/anthropic", headers=headers
        )
        account = await Account.get_for_username(druks_db, "me@example.com")
        sign_in = await AnthropicProvider.get_sign_in(account.id)
        waiting = await read_model_card(client, "me@example.com")
        refused = await client.post(code_path, json={"code": "spent"}, headers=headers)
        mismatched = await client.post(code_path, json={"code": "a#another-flow"}, headers=headers)
        connected = await client.post(code_path, json={"code": "fresh"}, headers=headers)
        card = await read_model_card(client, "me@example.com")
        identity = (await client.get("/api/auth/me", headers=headers)).json()

    assert (opened.status_code, opened.headers["location"]) == (302, sign_in["page"])
    assert parse_qs(urlsplit(sign_in["page"]).query)["redirect_uri"] == [
        "https://console.anthropic.com/oauth/code/callback"
    ]
    claude = waiting["cards"][0]
    _, form = claude["blocks"]
    assert [field["name"] for field in form["fields"]] == ["code"]
    assert [extra["label"] for extra in form["extraActions"]] == ["Cancel"]
    # A failed code keeps the flow, so a later code for it still connects.
    assert [error.json()["detail"] for error in (refused, mismatched)] == [
        [{"loc": ["body", "code"], "msg": message, "type": "value_error"}]
        for message in (
            "The provider rejected the connect: invalid_grant",
            "That code is from a different connect attempt — start it again.",
        )
    ]
    assert connected.status_code == 204
    subscription = await VaultSecret.lookup(
        druks_db, SecretKind.SUBSCRIPTION, Audience.provider("anthropic"), account.id
    )
    assert subscription.secrets["claudeAiOauth"]["accessToken"] == "fresh"
    assert (card["title"], card["text"]) == ("Connected", "Your Claude plan is connected.")
    assert identity["onboardingStepsDone"] == 1
    onboarding = await Conversation.get_onboarding(druks_db, account.id)
    await druks_db.refresh(onboarding, ["messages"])
    assert [message.body for message in onboarding.messages if message.is_internal] == [
        MODEL_MESSAGE.format(model="anthropic/claude-opus-4-7")
    ]
    start_workflow.assert_awaited_once_with(deliver, onboarding.id)


async def test_an_installation_on_setup_tokens_takes_a_pasted_token_in_the_card(
    tmp_path, monkeypatch, druks_db
):
    start_workflow = AsyncMock()
    monkeypatch.setattr("druks.durable.engine.start_workflow", start_workflow)
    monkeypatch.setattr(AnthropicProvider, "refresh_catalog", AsyncMock())
    app = header_app(tmp_path, providers={"anthropic": {"sign_in": "setup_token"}})
    async with asgi_client(app) as client:
        # A member's connect leaves the shared defaults as they are.
        await client.get("/api/auth/me", headers={IDENTITY_HEADER: "admin@example.com"})
        card = await read_model_card(client, "me@example.com")
        pasted = await client.post(
            "/api/apps/chat/onboarding/model/sign-ins/anthropic/token",
            json={"token": "sk-ant-oat01-pasted"},
            headers={IDENTITY_HEADER: "me@example.com"},
        )

    [paste] = card["cards"][0]["controls"]
    assert (paste["label"], paste["operation"]) == ("Paste a setup token", "paste_claude_token")
    assert [(field["field"], field["name"]) for field in paste["fields"]] == [("secret", "token")]
    assert pasted.status_code == 204
    account = await Account.get_for_username(druks_db, "me@example.com")
    subscription = await VaultSecret.lookup(
        druks_db, SecretKind.SUBSCRIPTION, Audience.provider("anthropic"), account.id
    )
    assert subscription.secrets["claudeAiOauth"]["accessToken"] == "sk-ant-oat01-pasted"
    onboarding = await Conversation.get_onboarding(druks_db, account.id)
    start_workflow.assert_awaited_once_with(deliver, onboarding.id)


async def test_sign_in_with_chatgpt_shows_the_code_and_starts_the_workflow_that_waits(
    tmp_path, monkeypatch, druks_db
):
    monkeypatch.setattr(pbase, "post_token", AsyncMock(return_value=_DEVICE_CODE))
    start_workflow = AsyncMock()
    monkeypatch.setattr("druks.durable.engine.start_workflow", start_workflow)
    async with asgi_client(header_app(tmp_path)) as client:
        started = await client.post(
            "/api/apps/chat/onboarding/model/sign-ins/openai",
            headers={IDENTITY_HEADER: "me@example.com"},
        )
        card = await read_model_card(client, "me@example.com")

    assert started.status_code == 204
    account = await Account.get_for_username(druks_db, "me@example.com")
    onboarding = await Conversation.get_onboarding(druks_db, account.id)
    sign_in = await OpenAiProvider.get_sign_in(account.id)
    start_workflow.assert_awaited_once_with(
        wait_for_sign_in, account.id, sign_in["flow_id"], onboarding.id, 5
    )
    chatgpt = card["cards"][1]
    setting, code, _ = chatgpt["blocks"]
    assert "turn on device code authorization for Codex" in setting["text"]
    assert [fact["value"]["text"] for fact in code["facts"]] == ["ABCD-EFGH"]
    assert [(control["label"], control.get("url")) for control in chatgpt["controls"]] == [
        ("Cancel", None),
        ("Open OpenAI", "https://auth.openai.com/codex/device"),
    ]


_APPROVAL = [
    _resp(403, ""),
    _resp(404, ""),
    _resp(200, {"authorization_code": "thecode", "code_verifier": "theverifier"}),
    _resp(
        200,
        {
            "access_token": _jwt(
                {
                    "https://api.openai.com/auth": {"chatgpt_account_id": "acc-9"},
                    "https://api.openai.com/profile": {"email": "c@example.com"},
                    "exp": 4102444800,
                }
            ),
            "refresh_token": "RT",
            "id_token": "ID",
        },
    ),
]


@pytest.mark.parametrize(
    ("ending", "answers", "waits", "failure"),
    [
        ("approval", _APPROVAL, 2, None),
        ("cancel", [_resp(400, "expired")], 0, None),
        ("deadline", [_resp(400, "expired")], 0, ""),
        (
            "refusal",
            [_resp(400, "expired")],
            0,
            "OpenAI rejected the device code (HTTP 400). Try again.",
        ),
    ],
)
async def test_the_workflow_that_waits_stores_only_an_approved_plan(
    monkeypatch, druks_db, direct_steps, ending, answers, waits, failure
):
    account = await Account.get_or_create(druks_db, "me@example.com")
    onboarding = await Conversation.create_onboarding(druks_db, account_id=account.id)
    _mock_post(monkeypatch, _resp(200, _DEVICE_CODE), *answers)
    # A stored plan reads its usage and its models, which would call OpenAI.
    monkeypatch.setattr(pbase.Provider, "poll_usage", AsyncMock())
    monkeypatch.setattr(pbase.Provider, "refresh_catalog", AsyncMock())
    polls = []
    poll_sign_in = workflows.poll_sign_in

    async def record_poll(*args):
        polls.append(await poll_sign_in(*args))
        return polls[-1]

    sleep, publish, start = AsyncMock(), AsyncMock(), AsyncMock()
    monkeypatch.setattr(workflows, "poll_sign_in", record_poll)
    monkeypatch.setattr("druks.durable.engine.sleep", sleep)
    monkeypatch.setattr(workflows.service, "publish", publish)
    monkeypatch.setattr("druks.durable.engine.start_workflow", start)
    with monkeypatch.context() as clock:
        if ending == "deadline":
            clock.setattr(pbase, "_utc_now", lambda: datetime.now(UTC) - timedelta(hours=1))
        flow_id = (await OpenAiProvider.start_sign_in(account.id))["connection_id"]
    if ending == "cancel":
        await OpenAiProvider.end_sign_in(account.id)

    await inspect.unwrap(wait_for_sign_in)(account.id, flow_id, onboarding.id, 5)

    delivered = [onboarding.id] if ending == "approval" else []
    # DBOS keeps the result of each poll in Postgres, so a poll returns no credential.
    assert polls == [{"is_waiting": True, "conversation_id": None}] * waits + [
        {"is_waiting": False, "conversation_id": next(iter(delivered), None)}
    ]
    assert sleep.await_args_list == [call(5)] * waits
    publish.assert_awaited_once_with(onboarding.id, {"type": "messages"})
    assert start.await_args_list == [call(deliver, conversation) for conversation in delivered]
    subscriptions = await VaultSecret.list_subscriptions(druks_db)
    assert [row.identity for row in subscriptions] == [{"email": "c@example.com"}] * len(delivered)
    sign_in = await OpenAiProvider.get_sign_in(account.id)
    assert (sign_in and sign_in["failure"]) == failure


def _mock_get(monkeypatch, response: httpx.Response) -> list[dict]:
    calls = []

    async def fake_get(self, url, *, headers=None, **_kwargs):
        calls.append({"url": url, "headers": headers})
        return response

    monkeypatch.setattr(pbase.httpx.AsyncClient, "get", fake_get)
    return calls


@pytest.mark.parametrize(
    ("provider", "label", "url", "header"),
    [
        (
            "anthropic",
            "Anthropic",
            "https://api.anthropic.com/v1/models?limit=100",
            ("x-api-key", "the-key"),
        ),
        (
            "openai",
            "OpenAI",
            "https://api.openai.com/v1/models",
            ("Authorization", "Bearer the-key"),
        ),
    ],
)
async def test_a_refused_key_makes_one_call_and_stores_nothing(
    tmp_path, monkeypatch, druks_db, provider, label, url, header
):
    calls = _mock_get(monkeypatch, _resp(401, "invalid key"))
    async with asgi_client(header_app(tmp_path)) as client:
        response = await client.post(
            "/api/apps/chat/onboarding/model/keys",
            json={"provider": provider, "key": "the-key"},
            headers={IDENTITY_HEADER: "admin@example.com"},
        )

    assert response.status_code == 422
    assert response.json()["detail"] == [
        {
            "loc": ["body", "provider"],
            "msg": f"{label} refused the key (unauthorized). Check the key, and paste it again.",
            "type": "value_error",
        }
    ]
    name, value = header
    assert [(call["url"], call["headers"][name]) for call in calls] == [(url, value)]
    assert await VaultSecret.list_keys(druks_db) == []


async def test_a_key_that_passes_its_check_joins_the_installation_for_an_admin(
    tmp_path, monkeypatch, druks_db
):
    monkeypatch.setattr("druks.durable.engine.start_workflow", AsyncMock())
    models = {"data": [{"id": "claude-opus-4-7", "display_name": "Claude Opus 4.7"}]}
    _mock_get(monkeypatch, _resp(200, models))
    body = {"provider": "anthropic", "key": " sk-ant-1 "}
    headers = {IDENTITY_HEADER: "admin@example.com"}
    async with asgi_client(header_app(tmp_path)) as client:
        added = await client.post(
            "/api/apps/chat/onboarding/model/keys", json=body, headers=headers
        )
        refused = await client.post(
            "/api/apps/chat/onboarding/model/keys",
            json=body,
            headers={IDENTITY_HEADER: "member@example.com"},
        )
        # The card checks only an Anthropic or OpenAI key.
        other = await client.post(
            "/api/apps/chat/onboarding/model/keys",
            json={"provider": "openrouter", "key": "sk-or-1"},
            headers=headers,
        )

    assert (added.status_code, refused.status_code, other.status_code) == (204, 403, 422)
    [key] = await VaultSecret.list_keys(druks_db)
    assert (key.audience_name, key.secrets["value"]) == ("anthropic", "sk-ant-1")


@pytest.mark.parametrize(
    ("sign_in", "credential_type", "other_type"),
    [("oauth", LOGIN, SETUP_TOKEN), ("setup_token", SETUP_TOKEN, LOGIN)],
)
async def test_a_connect_refreshes_only_the_model_list_of_its_type_of_login(
    tmp_path, monkeypatch, druks_db, sign_in, credential_type, other_type
):
    settings = make_settings(tmp_path, providers={"anthropic": {"sign_in": sign_in}})
    monkeypatch.setattr(pbase, "get_settings", lambda: settings)
    monkeypatch.setattr(pbase.Provider, "poll_usage", AsyncMock())
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    me = await Account.get_or_create(druks_db, "me@example.com")
    await VaultSecret.paste(druks_db, Audience.provider("anthropic"), "sk-ant", pasted_by=admin)
    key_list = [{"id": "anthropic/claude-opus-4-7", "label": "Opus"}]
    await ProviderCatalog.create(druks_db, "anthropic", key_list, label="Anthropic")
    other_list = [{"id": "anthropic/claude-sonnet-4-6", "label": "Sonnet"}]
    await ProviderCatalog.create(
        druks_db, "anthropic", other_list, label="Anthropic", credential_type=other_type
    )
    calls = _mock_get(monkeypatch, _resp(200, {"data": [{"id": "claude-fable-5"}]}))

    if sign_in == "oauth":
        expires_at = datetime.now(UTC) + timedelta(hours=2)
        block = {"accessToken": "plan-token", "expiresAt": int(expires_at.timestamp() * 1000)}
        completed = CompletedConnect(
            payload={"claudeAiOauth": block},
            provider_email="me@example.com",
            expires_at=expires_at,
            refresh_token_expires_at=None,
            account_id=me.id,
        )
        await connect_subscription(druks_db, AnthropicProvider, me, completed)
        token = "plan-token"
    else:
        token = "sk-ant-oat01-plan"
        await connect_token(druks_db, AnthropicProvider, me, token)

    assert [call["headers"]["Authorization"] for call in calls] == [f"Bearer {token}"]
    assert (await ProviderCatalog.lookup(druks_db, "anthropic")).models == key_list
    assert (await ProviderCatalog.lookup(druks_db, "anthropic", other_type)).models == other_list
    assert (await ProviderCatalog.lookup(druks_db, "anthropic", credential_type)).models == [
        {"id": "anthropic/claude-fable-5", "label": "claude-fable-5"}
    ]


async def _connect(
    session, email: str, provider: str, billing: str = "subscription"
) -> VaultSecret:
    """A model connect of the account ``email``: its subscription at ``provider``, or the
    installation's key there, which the account pastes."""
    account = await Account.get_or_create(session, email)
    if billing == "api_key":
        return await VaultSecret.paste(
            session, Audience.provider(provider), "the-key", pasted_by=account
        )
    return await VaultSecret.store(
        session,
        SecretKind.SUBSCRIPTION,
        Audience.provider(provider),
        account_id=account.id,
        secrets=_LOGINS[provider],
        identity={"email": email},
    )


async def _get_defaults(session) -> tuple[str, str, str]:
    settings = await InstallationSettings.get_or_create(session)
    return settings.default_harness, settings.default_model, settings.default_billing


@pytest.mark.parametrize(
    ("provider", "billing", "defaults"),
    [
        ("openai", "subscription", ("codex", "openai/gpt-5.5", "subscription")),
        ("anthropic", "api_key", ("claude", "anthropic/claude-opus-4-7", "api_key")),
    ],
)
async def test_an_admins_first_model_runs_the_shared_defaults(
    druks_db, provider, billing, defaults
):
    credential = await _connect(druks_db, "admin@example.com", provider, billing)
    admin = await Account.get_or_create(druks_db, "admin@example.com")

    await set_shared_defaults(druks_db, admin, credential)

    assert await _get_defaults(druks_db) == defaults


@pytest.mark.parametrize(
    ("billing", "model"),
    [("subscription", "openai/gpt-6.1-sol"), ("api_key", "openai/gpt-5.4")],
)
async def test_an_admins_first_model_runs_a_model_of_the_list_of_its_credential(
    druks_db, billing, model
):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    key_list = [{"id": "openai/gpt-5.4", "label": "gpt-5.4"}]
    await ProviderCatalog.create(druks_db, "openai", key_list, label="OpenAI")
    plan_list = [{"id": "openai/gpt-6.1-sol", "label": "GPT-6.1-Sol"}]
    await ProviderCatalog.create(
        druks_db, "openai", plan_list, label="OpenAI", credential_type=LOGIN
    )
    credential = await _connect(druks_db, "admin@example.com", "openai", billing)

    await set_shared_defaults(druks_db, admin, credential)

    assert await _get_defaults(druks_db) == ("codex", model, billing)


async def test_a_members_model_leaves_the_shared_defaults(druks_db):
    await Account.get_or_create(druks_db, "admin@example.com")
    credential = await _connect(druks_db, "member@example.com", "openai")
    member = await Account.get_or_create(druks_db, "member@example.com")

    await set_shared_defaults(druks_db, member, credential)

    assert await _get_defaults(druks_db) == (
        "claude",
        "anthropic/claude-opus-4-7",
        "subscription",
    )


async def test_a_model_leaves_shared_defaults_that_already_run(druks_db):
    await _connect(druks_db, "admin@example.com", "anthropic")
    credential = await _connect(druks_db, "admin@example.com", "openai")
    admin = await Account.get_or_create(druks_db, "admin@example.com")

    await set_shared_defaults(druks_db, admin, credential)

    assert await _get_defaults(druks_db) == (
        "claude",
        "anthropic/claude-opus-4-7",
        "subscription",
    )


async def test_defaults_that_an_agent_refuses_stay_and_the_model_is_kept(druks_db):
    # Chat's Bot keeps an Anthropic model of its own, which Codex does not run.
    await SettingsOverride.set_agent_model(druks_db, Chat.bot.id, "anthropic/claude-sonnet-4-6")
    credential = await _connect(druks_db, "admin@example.com", "openai")
    admin = await Account.get_or_create(druks_db, "admin@example.com")

    await set_shared_defaults(druks_db, admin, credential)

    assert await _get_defaults(druks_db) == (
        "claude",
        "anthropic/claude-opus-4-7",
        "subscription",
    )
    assert await VaultSecret.list_subscriptions(druks_db, account_id=admin.id) == [credential]
