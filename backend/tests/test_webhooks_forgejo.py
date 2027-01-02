import hashlib
import hmac
import json
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from druks.registry import service_registry
from druks.testing import make_settings
from fastapi import HTTPException

SECRET = "druks-forgejo-webhook-secret"
REPOSITORY = {"id": 7, "full_name": "acme/skills", "default_branch": "main"}
PUSH = {
    "ref": "refs/heads/main",
    "after": "bffeb74224043ba2feb48d137756c8a9331c449a",
    "repository": REPOSITORY,
    "commits": [],
}
# A push to another branch than the default one.
BRANCH_PUSH = {**PUSH, "ref": "refs/heads/fix-login"}
ISSUE = {"action": "opened", "issue": {"id": 5, "number": 1}, "repository": REPOSITORY}


def sign(body: bytes, secret: str = SECRET) -> str:
    """The X-Forgejo-Signature of a delivery: the HMAC-SHA256 of its body, in hex."""
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


@pytest.fixture
def webhooks(declared_services, monkeypatch):
    # No app of the suite uses Forgejo, so only these tests declare it.
    service_registry.register(import_module("druks.services.forgejo").Forgejo)
    module = import_module("druks.services.forgejo.webhooks")
    card = SimpleNamespace(
        identity={"host": "git.example.com", "login": "druks"},
        secrets={"api_key": "secret-forgejo-token", "webhook_secret": SECRET},
    )
    monkeypatch.setattr(module.Forgejo, "get", AsyncMock(return_value=card))
    return module


async def test_forgejo_delivering_a_push_again_publishes_it_one_time(
    webhooks, druks_client, monkeypatch
):
    published = []

    async def publish(_session, name, **facts):
        published.append((name, facts))

    monkeypatch.setattr("druks.signals.publish", publish)

    for delivery_id, event, payload in [
        ("0f8e2c1a-5b7d-4e3f-9a6b-1c2d3e4f5a6b", "push", PUSH),
        ("0f8e2c1a-5b7d-4e3f-9a6b-1c2d3e4f5a6b", "push", PUSH),
        ("6f7a8b9c-0d1e-4f2a-8b3c-4d5e6f7a8b9c", "push", BRANCH_PUSH),
        ("3c4d5e6f-7a8b-4c9d-8e0f-1a2b3c4d5e6f", "issues", ISSUE),
    ]:
        body = json.dumps(payload).encode()
        answer = await druks_client.post(
            "/_external/forgejo/events/",
            content=body,
            headers={
                "x-forgejo-delivery": delivery_id,
                "x-forgejo-event": event,
                "x-forgejo-signature": sign(body),
            },
        )
        assert answer.status_code == 200

    assert published == [
        ("forgejo.repo_pushed", {"repo": "acme/skills", "to_default_branch": True}),
        ("forgejo.repo_pushed", {"repo": "acme/skills", "to_default_branch": False}),
    ]


@pytest.mark.parametrize(
    "headers",
    [{"x-forgejo-signature": sign(b"{}", "another-secret")}, {}],
    ids=["another secret", "no signature"],
)
async def test_a_delivery_is_authentic_only_with_a_signature_of_the_secret(
    webhooks, tmp_path, headers
):
    events = webhooks.ForgejoEvents(
        request=SimpleNamespace(headers=headers), kwargs={}, settings=make_settings(tmp_path)
    )
    events.raw_body = b"{}"

    with pytest.raises(HTTPException) as refused:
        await events.request_is_authentic()

    assert refused.value.status_code == 401
