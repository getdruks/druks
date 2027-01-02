import hashlib
import hmac
from datetime import UTC, datetime, timedelta
from importlib import import_module

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from conftest import snapshot_webhooks
from druks.accounts.context import Delivery, current_delivery
from druks.core.tasks import reap_webhook_deliveries
from druks.database import configure_session
from druks.db import db_session
from druks.exceptions import PermissionDenied
from druks.models import Base
from druks.registry import event_registry, webhook_registry
from druks.settings import Settings, configure_settings
from druks.signals import is_following_event, subscribe
from druks.testing import TEST_DATABASE_URL
from druks.webhooks import InvalidWebhookError, Webhook, WebhookEvent, verify_hmac_sha256
from druks.webhooks.exceptions import EventNameTakenError
from druks.webhooks.models import WebhookDelivery
from druks.webhooks.router import match_webhook
from druks.webhooks.router import router as webhooks_router
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from fastapi.testclient import TestClient
from pydantic import BaseModel
from sqlalchemy import NullPool, inspect, select, text
from sqlalchemy.ext.asyncio import create_async_engine
from starlette.requests import ClientDisconnect, Request


@pytest.fixture(autouse=True)
def _isolated_registry():
    """Snapshot the global webhook registry and the event classes around every test.

    Defining Webhook subclasses registers them globally via
    ``__init_subclass__``. Restore the pre-test state so tests don't
    bleed registrations into each other.
    """
    restore = snapshot_webhooks()
    yield
    restore()


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        data_dir=tmp_path,
        secrets={
            "secrets_key": "MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA=",
        },
    )


# Registration & path derivation


def test_concrete_subclass_registers_automatically():
    class Hook(Webhook):
        provider = "acme"
        category = "events"

        async def request_is_authentic(self):
            return True

        def get_action(self):
            return "noop"

    assert Hook in webhook_registry.all()
    assert Hook.path == "acme/events/"


def test_abstract_subclass_does_not_register():
    class Mid(Webhook):
        abstract = True

    assert Mid not in webhook_registry.all()


def test_grandchild_of_abstract_does_register():
    class Mid(Webhook):
        abstract = True

    class Hook(Mid):
        provider = "acme"
        category = "alerts"

        async def request_is_authentic(self):
            return True

        def get_action(self):
            return "noop"

    assert Hook in webhook_registry.all()
    assert Mid not in webhook_registry.all()


def test_concrete_without_provider_and_category_raises():
    with pytest.raises(TypeError, match="provider"):

        class Hook(Webhook):
            async def request_is_authentic(self):
                return True

            def get_action(self):
                return "noop"


def test_explicit_path_overrides_provider_category_default():
    class Hook(Webhook):
        path = "custom/path/"
        provider = "ignored"
        category = "ignored"

        async def request_is_authentic(self):
            return True

        def get_action(self):
            return "noop"

    assert Hook.path == "custom/path/"


# Registry lookup


def test_registry_lookup_returns_class_and_empty_kwargs():
    class Hook(Webhook):
        provider = "alpha"
        category = "events"

        async def request_is_authentic(self):
            return True

        def get_action(self):
            return "noop"

    cls, kwargs = match_webhook("alpha/events/")
    assert cls is Hook
    assert kwargs == {}


def test_registry_lookup_extracts_url_params():
    class Hook(Webhook):
        path = "tenant/{tenant_id}/events/"
        provider = "tenant"
        category = "events"

        async def request_is_authentic(self):
            return True

        def get_action(self):
            return "noop"

    cls, kwargs = match_webhook("tenant/abc-123/events/")
    assert cls is Hook
    assert kwargs == {"tenant_id": "abc-123"}


def test_registry_lookup_misses_raise_invalid_webhook_error():
    with pytest.raises(InvalidWebhookError):
        match_webhook("unknown/path/")


def test_lookup_picks_up_a_late_registration():
    with pytest.raises(InvalidWebhookError):
        match_webhook("late/events/")

    class Hook(Webhook):
        provider = "late"
        category = "events"

        async def request_is_authentic(self):
            return True

        def get_action(self):
            return "noop"

    cls, _ = match_webhook("late/events/")
    assert cls is Hook


# respond() dispatch


def _client_for(*hook_classes: type[Webhook], settings: Settings) -> TestClient:
    """Build a tiny FastAPI app mounting just the webhooks router.

    The hook classes are passed in for clarity (they self-register on
    definition; this just documents which hooks the test exercises).
    Use as a context manager: delivery marking talks to Redis, and only the
    ``with`` form gives every request one shared event loop for that client.
    """
    configure_settings(settings)
    app = FastAPI()
    app.include_router(webhooks_router)
    return TestClient(app, raise_server_exceptions=False)


def test_dispatch_calls_matching_on_action_method(settings):
    class Hook(Webhook):
        provider = "dispatch"
        category = "events"

        async def request_is_authentic(self):
            return True

        def get_action(self):
            return "ping"

        async def on_ping(self):
            return JSONResponse({"pong": self.data.get("seq")})

    with _client_for(Hook, settings=settings) as client:
        response = client.post("/_external/dispatch/events/", json={"seq": 7})
    assert response.status_code == 200
    assert response.json() == {"pong": 7}


def test_dispatch_unhandled_action_falls_through_to_on_unhandled(settings):
    seen: list[str] = []

    class Hook(Webhook):
        provider = "fallback"
        category = "events"

        async def request_is_authentic(self):
            return True

        def get_action(self):
            return "no_method_for_this"

        async def on_unhandled(self, action: str) -> Response:
            seen.append(action)
            return JSONResponse({"unhandled": action}, status_code=202)

    with _client_for(Hook, settings=settings) as client:
        response = client.post("/_external/fallback/events/", json={})
    assert response.status_code == 202
    assert response.json() == {"unhandled": "no_method_for_this"}
    assert seen == ["no_method_for_this"]


def test_dispatch_request_is_authentic_false_raises_401(settings):
    class Hook(Webhook):
        provider = "auth"
        category = "events"

        async def request_is_authentic(self):
            return False

        def get_action(self):
            return "ping"

    with _client_for(Hook, settings=settings) as client:
        response = client.post("/_external/auth/events/", json={})
    assert response.status_code == 401


def test_dispatch_request_is_authentic_may_raise_http_exception(settings):
    class Hook(Webhook):
        provider = "rich"
        category = "events"

        async def request_is_authentic(self):
            raise HTTPException(status_code=403, detail="Forbidden by policy.")

        def get_action(self):
            return "ping"

    with _client_for(Hook, settings=settings) as client:
        response = client.post("/_external/rich/events/", json={})
    assert response.status_code == 403


def test_sender_disconnect_logs_one_line_without_a_traceback(settings, monkeypatch, caplog):
    class Hook(Webhook):
        provider = "gone"
        category = "events"

    async def body(self):
        raise ClientDisconnect()

    monkeypatch.setattr(Request, "body", body)
    with _client_for(Hook, settings=settings) as client, caplog.at_level("INFO"):
        response = client.post("/_external/gone/events/", json={})
    assert response.status_code == 400
    assert "webhook sender disconnected: /_external/gone/events/" in caplog.text
    assert "Traceback" not in caplog.text


def test_unknown_path_returns_404(settings):
    with _client_for(settings=settings) as client:
        response = client.post("/_external/nothing/here/", json={})
    assert response.status_code == 404


def test_trailing_slash_is_optional_on_request_url(settings):
    class Hook(Webhook):
        provider = "loose"
        category = "events"

        async def request_is_authentic(self):
            return True

        def get_action(self):
            return "ping"

        async def on_ping(self):
            return JSONResponse({"ok": True})

    with _client_for(Hook, settings=settings) as client:
        response = client.post("/_external/loose/events", json={})
    assert response.status_code == 200


def test_a_get_gets_the_answer_of_the_webhook_to_the_check_of_its_address(settings):
    class Hook(Webhook):
        provider = "checked"
        category = "events"

        async def respond_to_check(self):
            return PlainTextResponse(self.request.query_params["challenge"])

    with _client_for(Hook, settings=settings) as client:
        response = client.get("/_external/checked/events/", params={"challenge": "1158201444"})
    assert (response.status_code, response.text) == (200, "1158201444")


# Deduplication


def test_dedup_first_call_dispatches_second_call_short_circuits(settings):
    seen_pings: list[int] = []

    class Hook(Webhook):
        provider = "dedup"
        category = "events"

        async def request_is_authentic(self):
            return True

        def get_action(self):
            return "ping"

        def get_delivery_key(self):
            return self.data["key"]

        async def on_ping(self):
            seen_pings.append(self.data["seq"])
            return JSONResponse({"ok": True})

    with _client_for(Hook, settings=settings) as client:
        r1 = client.post("/_external/dedup/events/", json={"key": "K", "seq": 1})
        assert r1.status_code == 200
        assert r1.json() == {"ok": True}

        r2 = client.post("/_external/dedup/events/", json={"key": "K", "seq": 2})
        assert r2.status_code == 200
        assert r2.json() == {"accepted": False, "duplicate": True}

    assert seen_pings == [1]


def test_the_retry_of_a_delivery_whose_handler_failed_runs_the_handler_again(settings):
    attempts: list[int] = []

    class Hook(Webhook):
        provider = "flaky"
        category = "events"

        async def request_is_authentic(self):
            return True

        def get_delivery_key(self):
            return self.data["key"]

        def get_action(self):
            return "ping"

        async def on_ping(self):
            attempts.append(self.data["seq"])
            if len(attempts) == 1:
                raise RuntimeError("transient handler failure")
            return JSONResponse({"ok": True})

    with _client_for(Hook, settings=settings) as client:
        r1 = client.post("/_external/flaky/events/", json={"key": "K", "seq": 1})
        assert r1.status_code == 500

        r2 = client.post("/_external/flaky/events/", json={"key": "K", "seq": 2})
        assert r2.status_code == 200
        assert r2.json() == {"ok": True}
    assert attempts == [1, 2]


def test_a_refused_delivery_is_acknowledged_and_not_reprocessed(settings):
    attempts: list[int] = []

    class Hook(Webhook):
        provider = "refused"
        category = "events"

        async def request_is_authentic(self):
            return True

        def get_delivery_key(self):
            return self.data["key"]

        def get_action(self):
            return "ping"

        async def on_ping(self):
            attempts.append(self.data["seq"])
            raise PermissionDenied("refused")

    with _client_for(Hook, settings=settings) as client:
        first = client.post("/_external/refused/events/", json={"key": "K", "seq": 1})
        second = client.post("/_external/refused/events/", json={"key": "K", "seq": 2})
    assert first.status_code == 200
    assert first.json() == {"accepted": False, "refused": True}
    assert second.json() == {"accepted": False, "duplicate": True}
    assert attempts == [1]


def test_a_delivery_names_its_person_while_the_handler_runs(settings):
    seen = []

    class Hook(Webhook):
        provider = "linear"
        category = "person"

        async def request_is_authentic(self):
            return True

        def get_action(self):
            return "ping"

        def get_delivery_key(self):
            return "1"

        def get_actor_id(self):
            return "person-1"

        async def on_ping(self):
            seen.append(current_delivery.get())
            return JSONResponse({"ok": True})

    with _client_for(Hook, settings=settings) as client:
        response = client.post("/_external/linear/person/", json={})
    assert response.status_code == 200
    assert seen == [Delivery("linear", "1", "person-1")]


def test_the_retry_of_a_delivery_whose_commit_failed_runs_the_handler_again(settings):
    # A deferred check fails only at COMMIT, after the handler returned. Its own
    # engine, not druks_db: there a commit only releases a savepoint.
    attempts: list[int] = []

    class Hook(Webhook):
        provider = "unsaved"
        category = "events"

        async def request_is_authentic(self):
            return True

        def get_delivery_key(self):
            return self.data["key"]

        def get_action(self):
            return "ping"

        async def on_ping(self):
            attempts.append(self.data["seq"])
            if len(attempts) == 1:
                session = db_session()
                await session.execute(
                    text("CREATE TEMP TABLE claims (id int UNIQUE DEFERRABLE INITIALLY DEFERRED)")
                )
                await session.execute(text("INSERT INTO claims VALUES (1), (1)"))
            return JSONResponse({"ok": True})

    configure_session(create_async_engine(TEST_DATABASE_URL, poolclass=NullPool))
    with _client_for(Hook, settings=settings) as client:
        r1 = client.post("/_external/unsaved/events/", json={"key": "K", "seq": 1})
        assert r1.status_code == 500

        r2 = client.post("/_external/unsaved/events/", json={"key": "K", "seq": 2})
        assert r2.json() == {"ok": True}
    assert attempts == [1, 2]


async def test_the_task_removes_the_deliveries_older_than_30_days(druks_db):
    for key, days in (("old", 31), ("recent", 29)):
        received_at = Base.utc_now() - timedelta(days=days)
        druks_db.add(WebhookDelivery(provider="acme", key=key, received_at=received_at))
    await druks_db.flush()

    await reap_webhook_deliveries._function()

    kept = select(WebhookDelivery.key).where(WebhookDelivery.provider == "acme")
    assert list(await druks_db.scalars(kept)) == ["recent"]


async def test_the_migration_removes_the_table_and_adds_it(druks_db):
    migration = import_module("druks.migrations.versions.a7d3f0c95e18_add_the_webhook_deliveries")

    def run(connection, step) -> bool:
        with Operations.context(MigrationContext.configure(connection)):
            step()
        return inspect(connection).has_table(WebhookDelivery.__tablename__)

    connection = await druks_db.connection()
    assert not await connection.run_sync(run, migration.downgrade)
    assert await connection.run_sync(run, migration.upgrade)

    assert await WebhookDelivery.accept(druks_db, "github", "K")
    assert not await WebhookDelivery.accept(druks_db, "github", "K")


# Event classes


class Reader(BaseModel):
    name: str
    read_at: datetime


class ReportApproved(WebhookEvent):
    name = "test.report_approved"
    report_id: int
    approver: str
    approved_at: datetime | None = None
    readers: list[Reader] = []


async def test_an_event_publishes_its_fields_to_its_subscribers_in_their_types():
    received = []
    at = datetime(2026, 8, 8, 12, tzinfo=UTC)

    @subscribe("test.report_approved")
    async def record(**facts: object) -> None:
        received.append(facts)

    await ReportApproved(
        report_id=7, approver="ada", approved_at=at, readers=[Reader(name="bo", read_at=at)]
    ).publish()

    assert received == [
        {
            "report_id": 7,
            "approver": "ada",
            "approved_at": at,
            "readers": [{"name": "bo", "read_at": at}],
        }
    ]
    assert event_registry["test.report_approved"] is ReportApproved


class ApprovalHook(Webhook):
    """Publishes the approval of a report, and then fails as often as the test asks."""

    provider = "linear"
    category = "approvals"
    abstract = True
    failures = 0

    async def request_is_authentic(self):
        return True

    def get_delivery_key(self):
        return self.data["key"]

    def get_actor_id(self):
        return "person-1"

    def get_action(self):
        return "approved"

    async def on_approved(self):
        await ReportApproved(report_id=self.data["report"], approver="ada").publish()
        if type(self).failures:
            type(self).failures -= 1
            raise RuntimeError("down")
        return JSONResponse({"ok": True})


@pytest.fixture
def approve(druks_redis, druks_client):
    async def post(key: str, report: int = 7) -> dict:
        body = {"key": key, "report": report}
        return (await druks_client.post("/_external/linear/approvals/", json=body)).json()

    return post


async def test_a_subscriber_knows_the_delivery_and_runs_after_the_handler_answered(approve):
    done = []

    class Hook(ApprovalHook):
        async def on_approved(self):
            response = await super().on_approved()
            done.append("handler")
            return response

    @subscribe("test.report_approved", report_id=7)
    async def record(**_: object) -> None:
        done.append((current_delivery.get(), is_following_event.get()))

    assert await approve("K") == {"ok": True}

    assert done == ["handler", (Delivery("linear", "K", "person-1"), True)]


async def test_a_handler_that_fails_after_its_publish_sends_nothing_until_the_retry(approve):
    received = []

    class Hook(ApprovalHook):
        failures = 1

    @subscribe("test.report_approved")
    async def record(*, report_id: int, **_: object) -> None:
        received.append(report_id)

    with pytest.raises(RuntimeError, match="down"):
        await approve("K")
    assert received == []
    await approve("K")

    assert received == [7]


async def test_a_delivery_whose_subscriber_failed_is_not_processed_again(approve):
    tries = []

    class Hook(ApprovalHook):
        pass

    @subscribe("test.report_approved")
    async def fail(**_: object) -> None:
        tries.append("try")
        raise RuntimeError("never")

    # The harness shows the error of a subscriber, which the provider never sees.
    with pytest.raises(RuntimeError, match="never"):
        await approve("K")

    assert await approve("K") == {"accepted": False, "duplicate": True}
    assert tries == ["try"]


def test_a_second_class_of_an_event_is_refused():
    with pytest.raises(EventNameTakenError, match="ReportApproved is that event too"):

        class ReportApprovedAgain(WebhookEvent):
            name = "test.report_approved"
            report_id: int


# Signature helper


def test_verify_hmac_sha256_accepts_correct_signature():
    body = b'{"hello":"world"}'
    secret = "supersecret"
    sig = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()

    # Should not raise.
    verify_hmac_sha256(body, sig, secret)


def test_verify_hmac_sha256_rejects_bad_signature():
    with pytest.raises(HTTPException) as exc_info:
        verify_hmac_sha256(b"{}", "sha256=bogus", "secret")
    assert exc_info.value.status_code == 401


def test_verify_hmac_sha256_missing_signature_is_401():
    with pytest.raises(HTTPException) as exc_info:
        verify_hmac_sha256(b"{}", None, "secret")
    assert exc_info.value.status_code == 401


def test_verify_hmac_sha256_missing_secret_is_500():
    with pytest.raises(HTTPException) as exc_info:
        verify_hmac_sha256(b"{}", "sha256=anything", "")
    assert exc_info.value.status_code == 500
