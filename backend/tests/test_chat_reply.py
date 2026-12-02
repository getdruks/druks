import asyncio
from contextlib import nullcontext
from subprocess import CompletedProcess
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from drukbox_sdk.exceptions import SandboxAuthError
from druks.chat import service
from druks.chat.exceptions import ChatBridgeError
from druks.harnesses.claude import ClaudeHarness
from druks.sandbox import client
from druks.sandbox.exceptions import TemplateUnavailable
from sqlalchemy.ext.asyncio import AsyncSession


@pytest.fixture
def chat_box(monkeypatch, tmp_path):
    session = AsyncMock(spec=AsyncSession)
    identity = SimpleNamespace(id="identity-1", bind=AsyncMock(), revoke=AsyncMock())
    record = SimpleNamespace(id="host-1", private_key=None)
    provider = SimpleNamespace(
        create_host=AsyncMock(return_value=record),
        delete_host=AsyncMock(),
        aclose=AsyncMock(),
    )
    host = SimpleNamespace(
        id=record.id,
        exec=AsyncMock(return_value=CompletedProcess([], 0, "An agent draft", "")),
        aclose=AsyncMock(),
    )
    config = SimpleNamespace(
        harness_class=ClaudeHarness,
        model=ClaudeHarness.default_model,
        identity={},
        secret_refs=[],
        secrets={},
        secrets_hash="",
    )
    monkeypatch.setattr(
        service, "get_app", lambda _: SimpleNamespace(bot=SimpleNamespace(id="bot"))
    )
    monkeypatch.setattr(service, "get_config", AsyncMock(return_value=config))
    monkeypatch.setattr(service, "get_chat_connections", AsyncMock(return_value=((), [], [])))
    monkeypatch.setattr(service, "lock", lambda _: nullcontext())
    monkeypatch.setattr(
        service,
        "get_druks_mcp_server",
        lambda **_: SimpleNamespace(name="druks", url="https://druks.example.com/mcp"),
    )
    monkeypatch.setattr(
        service, "get_druks_account_token", AsyncMock(return_value=SimpleNamespace(id="token-1"))
    )
    monkeypatch.setattr(service, "get_template_id", AsyncMock(return_value="chat-template"))
    monkeypatch.setattr(service.SandboxIdentity, "lookup", AsyncMock(return_value=None))
    monkeypatch.setattr(service.SandboxIdentity, "create", AsyncMock(return_value=(identity, {})))
    monkeypatch.setattr(service.Bridge, "start", AsyncMock())
    monkeypatch.setattr(client.sandbox_client, "_api", lambda: provider)
    monkeypatch.setattr(client.Client, "_revoke_identity", AsyncMock())
    monkeypatch.setattr(client, "Host", lambda **_: host)
    monkeypatch.setattr(client, "_upload_helper_script", AsyncMock())
    monkeypatch.setattr(
        client,
        "get_settings",
        lambda: SimpleNamespace(sandbox_keys_dir=tmp_path),
    )
    return session, identity, record, provider, host


@pytest.mark.parametrize("operation", ["create_host", "bind"])
async def test_reply_deadline_deletes_a_box_that_finishes_after_cancellation(
    chat_box, monkeypatch, operation
):
    session, identity, record, provider, host = chat_box
    started = asyncio.Event()
    finish = asyncio.Event()
    finished = asyncio.Event()

    async def finish_provisioning(*args, **kwargs):
        started.set()
        await finish.wait()
        finished.set()
        return record

    if operation == "create_host":
        provider.create_host.side_effect = finish_provisioning
    else:
        identity.bind.side_effect = finish_provisioning

    deadline = asyncio.timeout(None)
    monkeypatch.setattr(service, "asyncio", SimpleNamespace(timeout=lambda _: deadline))
    reply = asyncio.create_task(service.get_reply(session, "account-1", "Draft an agent"))
    try:
        await asyncio.wait_for(started.wait(), timeout=1)
        deadline.reschedule(asyncio.get_running_loop().time())
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        provider.delete_host.assert_not_awaited()
        provider.aclose.assert_not_awaited()
        finish.set()
        with pytest.raises(ChatBridgeError, match="within three minutes"):
            await asyncio.wait_for(reply, timeout=1)
    finally:
        finish.set()
        await asyncio.gather(reply, return_exceptions=True)

    assert finished.is_set()
    client.sandbox_client._revoke_identity.assert_awaited_once_with(record.id)
    provider.delete_host.assert_awaited_once_with(record.id)
    provider.aclose.assert_awaited_once()
    host.exec.assert_not_awaited()
    if operation == "create_host":
        identity.revoke.assert_awaited_once()
        identity.bind.assert_not_awaited()
    else:
        identity.bind.assert_awaited_once()


@pytest.mark.parametrize(
    "operation,failure",
    [("template", TemplateUnavailable("missing")), ("create_host", SandboxAuthError("denied"))],
)
async def test_reply_reports_sandbox_start_failures(chat_box, monkeypatch, operation, failure):
    session, _, _, provider, host = chat_box
    if operation == "template":
        monkeypatch.setattr(service, "get_template_id", AsyncMock(side_effect=failure))
    else:
        provider.create_host.side_effect = failure

    with pytest.raises(ChatBridgeError, match="The Chat box could not start. Try again.") as error:
        await service.get_reply(session, "account-1", "Draft an agent")

    assert error.value.__cause__ is failure
    host.exec.assert_not_awaited()
