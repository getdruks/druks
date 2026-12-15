from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from conftest import connect_service
from drukbox_sdk import Secret
from druks import doctor
from druks.apps import App
from druks.browser.sessions import BrowserSession
from druks.chat.bridge import Bridge
from druks.db import db_session
from druks.registry import get_app
from druks.sandbox import templates
from druks.sandbox.datastructures import Sandbox
from druks.sandbox.exceptions import TemplateNotFound
from druks.secrets.models import VaultSecret
from druks.services.github.exceptions import GitHubAppHasNoWebhookError
from druks.settings import Machine, configure_settings, get_settings
from druks.testing import make_settings
from druks.workflows import Workflow
from sqlalchemy import text


@asynccontextmanager
async def _fixture_check_engine(_settings):
    from druks.db import db_session

    yield db_session().bind


_SECRETS_KEY = "MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA="


def _named(results: list[doctor.CheckResult], name: str) -> doctor.CheckResult:
    return next(result for result in results if result.name == name)


@pytest.fixture
def doctor_db(druks_db, monkeypatch: pytest.MonkeyPatch):
    """Point doctor's one-off engines at the test transaction, and rebind the
    fixture's session afterwards for teardown."""
    monkeypatch.setattr(doctor, "_check_engine", _fixture_check_engine)
    yield druks_db
    db_session.registry.set(druks_db)


async def _connect_github(slug: str = "druks-operator") -> VaultSecret:
    return await connect_service(
        "github",
        identity={"app_id": "12345", "slug": slug},
        secrets={
            "private_key": "-----BEGIN RSA PRIVATE KEY-----\n...\n-----END RSA PRIVATE KEY-----\n",
            "webhook_secret": "hook-secret",
        },
    )


def _github_identity_result(results: list[doctor.CheckResult]) -> doctor.CheckResult:
    return next(result for result in results if result.name == "github_identity")


async def test_service_identities_pending_when_a_required_service_is_absent(
    tmp_path: Path, doctor_db
) -> None:
    result = _github_identity_result(await doctor.check_service_identities(make_settings(tmp_path)))

    assert not result.ok
    assert result.pending
    assert "not connected" in result.detail


async def test_service_identities_report_the_connected_row(tmp_path: Path, doctor_db) -> None:
    await _connect_github()

    result = _github_identity_result(await doctor.check_service_identities(make_settings(tmp_path)))

    assert result.ok
    assert "app_id=12345" in result.detail
    assert "slug=druks-operator" in result.detail


async def test_installations_pending_without_a_connected_identity(
    tmp_path: Path, doctor_db
) -> None:
    # No github row → the zero-argument client can't even be built; doctor
    # reports it as pending operator setup instead of raising.
    result = await doctor.check_installations(make_settings(tmp_path))

    assert not result.ok
    assert result.pending
    assert "installations" in result.name
    assert "not connected" in result.detail


async def test_installations_lists_accounts(tmp_path: Path, doctor_db, monkeypatch) -> None:
    class _FakeClient:
        async def list_installation_accounts(self):
            return ("clawhaven",)

    async def _fake_client():
        return _FakeClient()

    monkeypatch.setattr("druks.services.github.Github.get_app_client", _fake_client)

    result = await doctor.check_installations(make_settings(tmp_path))

    assert result.ok
    assert "clawhaven" in result.detail


async def test_installations_pending_when_app_has_none(
    tmp_path: Path, doctor_db, monkeypatch
) -> None:
    class _FakeClient:
        async def list_installation_accounts(self):
            return ()

    async def _fake_client():
        return _FakeClient()

    monkeypatch.setattr("druks.services.github.Github.get_app_client", _fake_client)

    result = await doctor.check_installations(make_settings(tmp_path))

    assert not result.ok
    assert result.pending
    assert "no installations" in result.detail


async def test_installations_builds_the_client_from_the_row(
    tmp_path: Path, doctor_db, monkeypatch
) -> None:
    # The real zero-argument factory resolves the row inside doctor's own
    # bound session; the fake transport keeps GitHub out of it.
    await _connect_github()

    class _FakeClient:
        async def list_installation_accounts(self):
            return ("clawhaven",)

    real_factory = doctor.Github.get_app_client
    built: list[str] = []

    async def _tracking_factory():
        client = await real_factory()
        built.append(client._app_id)
        return _FakeClient()

    monkeypatch.setattr(doctor.Github, "get_app_client", _tracking_factory)

    result = await doctor.check_installations(make_settings(tmp_path))

    assert result.ok
    assert built == ["12345"]


@pytest.mark.parametrize(
    ("granted", "ok", "named"),
    [
        ({**doctor.Github.manifest["default_permissions"], "administration": "write"}, True, ""),
        ({"metadata": "read", "contents": "write"}, False, "checks: write"),
    ],
)
async def test_app_permissions_names_what_the_app_lacks(
    tmp_path: Path, doctor_db, monkeypatch, granted: dict[str, str], ok: bool, named: str
) -> None:
    class _FakeClient:
        async def get_app(self):
            return {"permissions": granted}

    async def _fake_client():
        return _FakeClient()

    monkeypatch.setattr("druks.services.github.Github.get_app_client", _fake_client)

    result = await doctor.check_app_permissions(make_settings(tmp_path))

    assert result.ok is ok
    assert named in result.detail


def _fake_app_client(monkeypatch, *, delivery=None, events=(), no_webhook=False) -> None:
    class _FakeClient:
        async def get_newest_webhook_delivery(self):
            if no_webhook:
                raise GitHubAppHasNoWebhookError
            return delivery

        async def get_app(self):
            return {"events": list(events)}

    async def _fake_client():
        return _FakeClient()

    monkeypatch.setattr("druks.services.github.Github.get_app_client", _fake_client)


@pytest.mark.parametrize(
    ("webhook_secret", "named"),
    [("", "has no webhook secret"), ("hook-secret", "set the same webhook secret")],
)
async def test_app_webhook_names_the_secret_when_druks_refused_the_newest_delivery(
    tmp_path: Path, doctor_db, monkeypatch, webhook_secret: str, named: str
) -> None:
    await connect_service(
        "github",
        identity={"app_id": "12345", "slug": "druks-operator"},
        secrets={"private_key": "pem", "webhook_secret": webhook_secret},
    )
    _fake_app_client(
        monkeypatch,
        delivery={"status_code": 401, "delivered_at": "2026-12-15T10:18:43Z"},
        events=doctor.Github.manifest["default_events"],
    )

    result = await doctor.check_app_webhook(make_settings(tmp_path))

    assert result.pending
    assert named in result.detail
    assert "Settings → Connections → Services" in result.detail


async def test_app_webhook_names_druks_toml_when_it_configures_github(
    tmp_path: Path, doctor_db, monkeypatch
) -> None:
    await _connect_github()
    services = {"github": {"app_id": "12345"}}
    configure_settings(get_settings().model_copy(update={"services": services}))
    _fake_app_client(
        monkeypatch,
        delivery={"status_code": 401, "delivered_at": "2026-12-15T10:18:43Z"},
        events=doctor.Github.manifest["default_events"],
    )

    result = await doctor.check_app_webhook(make_settings(tmp_path))

    assert result.pending
    assert "in druks.toml" in result.detail


async def test_app_webhook_names_the_url_when_a_delivery_failed_with_another_status(
    tmp_path: Path, doctor_db, monkeypatch
) -> None:
    await _connect_github()
    _fake_app_client(
        monkeypatch,
        delivery={"status_code": 404, "delivered_at": "2026-12-15T10:18:43Z"},
        events=doctor.Github.manifest["default_events"],
    )
    settings = make_settings(tmp_path, urls={"webhook_host": "hooks.example.com"})

    result = await doctor.check_app_webhook(settings)

    assert result.pending
    assert "got a 404" in result.detail
    assert "https://hooks.example.com/_external/github/events/" in result.detail


async def test_app_webhook_names_the_events_the_app_does_not_subscribe_to(
    tmp_path: Path, doctor_db, monkeypatch
) -> None:
    await _connect_github()
    _fake_app_client(monkeypatch, events=["push"])

    result = await doctor.check_app_webhook(make_settings(tmp_path))

    assert result.pending
    assert "does not subscribe to check_run" in result.detail
    assert "push," not in result.detail


@pytest.mark.parametrize(
    "delivery", [{"status_code": 200, "delivered_at": "2026-12-15T10:18:43Z"}, None]
)
async def test_app_webhook_passes_for_an_app_made_by_create_app(
    tmp_path: Path, doctor_db, monkeypatch, delivery: dict | None
) -> None:
    await _connect_github()
    _fake_app_client(
        monkeypatch,
        delivery=delivery,
        events=doctor.Github.manifest["default_events"],
    )

    result = await doctor.check_app_webhook(make_settings(tmp_path))

    assert result.ok


async def test_app_webhook_passes_for_an_app_with_no_webhook(
    tmp_path: Path, doctor_db, monkeypatch
) -> None:
    await connect_service(
        "github",
        identity={"app_id": "12345", "slug": "druks-operator"},
        secrets={"private_key": "pem"},
    )
    _fake_app_client(monkeypatch, no_webhook=True)

    result = await doctor.check_app_webhook(make_settings(tmp_path))

    assert result.ok
    assert result.detail == "operator App has no webhook"


async def test_app_webhook_asks_for_a_webhook_on_an_https_install(
    tmp_path: Path, doctor_db, monkeypatch
) -> None:
    await _connect_github()
    _fake_app_client(monkeypatch, no_webhook=True)
    settings = make_settings(tmp_path, urls={"webhook_host": "hooks.example.com"})

    result = await doctor.check_app_webhook(settings)

    assert result.pending
    assert "https://hooks.example.com/_external/github/events/" in result.detail


def test_data_dir_fails_when_missing(tmp_path: Path) -> None:
    missing = tmp_path / "absent"
    settings = make_settings(tmp_path, data_dir=missing)

    result = doctor.check_data_dir(settings)

    assert not result.ok
    assert "does not exist" in result.detail


def test_data_dir_passes_when_writable(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, data_dir=tmp_path)

    result = doctor.check_data_dir(settings)

    assert result.ok
    assert not (tmp_path / ".doctor-write-probe").exists()


def test_database_fails_when_unreachable(tmp_path: Path) -> None:
    settings = make_settings(
        tmp_path,
        database_url="postgresql+psycopg://druks:druks@127.0.0.1:1/druks",
    )

    result = doctor.check_database(settings)

    assert not result.ok


_CORE_SCRIPTS = ScriptDirectory.from_config(
    Config(str(Path(__file__).resolve().parent.parent / "druks" / "alembic.ini"))
)


async def _stamp(session, version_table: str, revision: str) -> None:
    """Hold ``revision`` in ``version_table`` for the test's transaction alone."""
    await session.execute(text(f"CREATE TABLE {version_table} (version_num varchar(32) NOT NULL)"))
    await session.execute(
        text(f"INSERT INTO {version_table} VALUES (:revision)"), {"revision": revision}
    )


async def test_migrations_fail_on_a_database_behind_the_build(tmp_path: Path, doctor_db) -> None:
    base = _CORE_SCRIPTS.get_base()
    await _stamp(doctor_db, "alembic_version", base)

    result = _named(await doctor.check_migrations(make_settings(tmp_path)), "migrations")

    assert not result.ok
    assert not result.pending
    assert base in result.detail
    assert _CORE_SCRIPTS.get_current_head() in result.detail
    assert "druks init-db" in result.detail


async def test_migrations_pass_at_the_head_of_the_build(tmp_path: Path, doctor_db) -> None:
    await _stamp(doctor_db, "alembic_version", _CORE_SCRIPTS.get_current_head())

    result = _named(await doctor.check_migrations(make_settings(tmp_path)), "migrations")

    assert result.ok


async def test_migrations_pass_on_a_revision_that_the_build_does_not_know(
    tmp_path: Path, doctor_db
) -> None:
    """A rollback to an older image leaves the revisions of the newer one."""
    await _stamp(doctor_db, "alembic_version", "0f1e2d3c4b5a")

    result = _named(await doctor.check_migrations(make_settings(tmp_path)), "migrations")

    assert result.ok
    assert "0f1e2d3c4b5a" in result.detail
    assert _CORE_SCRIPTS.get_current_head() in result.detail


async def test_migrations_fail_on_a_database_with_no_version_table(
    tmp_path: Path, doctor_db
) -> None:
    # The suite makes its schema with create_all, which makes no version table.
    result = _named(await doctor.check_migrations(make_settings(tmp_path)), "migrations")

    assert not result.ok
    assert not result.pending
    assert "druks init-db" in result.detail


async def test_migrations_read_an_app_history_from_its_own_version_table(
    tmp_path: Path, doctor_db
) -> None:
    await _stamp(doctor_db, "alembic_version_field_notes", "field_notes_0001")

    results = await doctor.check_migrations(make_settings(tmp_path))

    # The tables of the builtin apps and software_factory are in the migrations of Druks.
    assert {result.name for result in results} == {"migrations", "field_notes:migrations"}
    result = _named(results, "field_notes:migrations")
    assert not result.ok
    assert "field_notes_0001" in result.detail


async def test_migrations_pass_for_an_app_with_no_revisions_yet(
    tmp_path: Path, doctor_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    package_dir = tmp_path / "druks_field_notes"
    versions = package_dir / "migrations" / "versions"
    versions.mkdir(parents=True)
    (versions / ".gitkeep").touch()
    monkeypatch.setattr(get_app("field_notes"), "package_dir", classmethod(lambda cls: package_dir))

    result = _named(
        await doctor.check_migrations(make_settings(tmp_path)), "field_notes:migrations"
    )

    assert result.ok
    assert not result.pending


async def test_migrations_fail_when_the_database_is_unreachable(tmp_path: Path) -> None:
    settings = make_settings(
        tmp_path,
        database_url="postgresql+psycopg://druks:druks@127.0.0.1:1/druks",
    )

    results = await doctor.check_migrations(settings)

    assert [(result.name, result.ok) for result in results] == [("migrations", False)]


async def test_skills_fail_when_the_database_is_unreachable(tmp_path: Path) -> None:
    settings = make_settings(
        tmp_path,
        database_url="postgresql+psycopg://druks:druks@127.0.0.1:1/druks",
    )

    result = await doctor.check_skills(settings)

    assert not result.ok
    assert not result.pending


def test_redis_fails_on_unreachable_host(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, redis_url="redis://127.0.0.1:1/0")

    result = doctor.check_redis(settings)

    assert not result.ok
    assert "127.0.0.1:1" in result.detail


async def test_drukbox_passes_when_unconfigured(tmp_path: Path) -> None:
    """Sandbox URL empty → no drukbox to talk to."""
    settings = make_settings(tmp_path)
    assert settings.sandbox.service_url == ""

    result = await doctor.check_drukbox(settings)

    assert result.ok
    assert "not configured" in result.detail


_SANDBOX = {"service_url": "https://sb.test", "service_token": "t"}


@pytest.mark.parametrize(
    ("sandbox", "detail"),
    [
        ({}, "exe ok"),
        ({"provider": "docker"}, "exe ok; the default machine runs on docker"),
        ({"machines": {"standard": {"provider": "exe"}}, "machine": "standard"}, "exe ok"),
        (
            {"machines": {"standard": {"provider": "docker"}}, "machine": "standard"},
            "exe ok; the default machine runs on docker",
        ),
    ],
)
async def test_drukbox_names_the_provider_of_the_default_machine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sandbox: dict, detail: str
) -> None:
    api = SimpleNamespace(
        doctor=AsyncMock(return_value=SimpleNamespace(ok=True, active_provider="exe")),
        aclose=AsyncMock(),
    )
    monkeypatch.setattr(doctor, "SandboxAPI", lambda **kwargs: api)
    settings = make_settings(tmp_path, sandbox={**_SANDBOX, **sandbox})

    result = await doctor.check_drukbox(settings)

    assert (result.ok, result.detail) == (True, detail)


async def test_declared_sandboxes_pass_when_none_are_declared(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(doctor, "get_declared_sandboxes", lambda extra: {})
    settings = make_settings(tmp_path, sandbox={"service_url": "http://drukbox"})

    result = await doctor.check_declared_sandboxes(settings)

    assert result == doctor.CheckResult(
        name="sandbox_templates",
        ok=True,
        detail="no declared sandboxes",
    )


async def test_declared_sandboxes_include_the_browser_when_no_app_declares_a_session(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    declared_apps,
) -> None:
    class Notebook(App):
        name = "notebook"

    lookup = AsyncMock(return_value=SimpleNamespace(status="available"))
    monkeypatch.setattr(templates, "iter_apps", lambda: [Notebook])
    monkeypatch.setattr(doctor, "sandbox_client", SimpleNamespace(get_template=lookup))
    settings = make_settings(tmp_path, sandbox={"service_url": "http://drukbox"})

    await doctor.check_declared_sandboxes(settings)

    assert [call.kwargs["setup_script_hash"] for call in lookup.await_args_list] == [
        Bridge.sandbox.setup_script_hash,
        BrowserSession.sandbox.setup_script_hash,
    ]


@pytest.mark.parametrize(
    ("status", "ok", "pending"),
    [
        ("available", True, False),
        ("building", False, True),
        ("failed", False, False),
    ],
)
async def test_declared_sandboxes_report_template_status(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    status: str,
    ok: bool,
    pending: bool,
) -> None:
    declared = {"requirements-1": Sandbox(setup="sandboxes/setup.sh", provider="docker")}
    lookup = AsyncMock(return_value=SimpleNamespace(status=status))
    monkeypatch.setattr(doctor, "get_declared_sandboxes", lambda extra: declared)
    monkeypatch.setattr(
        doctor,
        "sandbox_client",
        SimpleNamespace(get_template=lookup),
    )
    settings = make_settings(tmp_path, sandbox={"service_url": "http://drukbox"})

    results = await doctor.check_declared_sandboxes(settings)

    lookup.assert_awaited_once_with(
        provider="docker", base_image="", setup_script_hash="requirements-1"
    )
    assert len(results) == 1
    assert results[0].ok is ok
    assert results[0].pending is pending
    assert "sandboxes/setup.sh on docker" in results[0].detail
    assert "requirements-1" in results[0].detail
    assert status in results[0].detail


async def test_declared_sandboxes_report_missing_template(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        doctor,
        "get_declared_sandboxes",
        lambda extra: {"requirements-1": Sandbox(setup="sandboxes/setup.sh")},
    )
    monkeypatch.setattr(
        doctor,
        "sandbox_client",
        SimpleNamespace(get_template=AsyncMock(side_effect=TemplateNotFound("missing"))),
    )
    settings = make_settings(tmp_path, sandbox={"service_url": "http://drukbox"})

    result = (await doctor.check_declared_sandboxes(settings))[0]

    assert not result.ok
    assert not result.pending
    assert "sandboxes/setup.sh" in result.detail
    assert "requirements-1" in result.detail
    assert "missing" in result.detail


async def test_declared_sandboxes_read_the_template_of_each_box_s_machine(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # An agent's box and Chat's box boot the template of the default machine's provider, and
    # the browser boots the one of the provider that its sandbox names.
    workflow_sandbox = Sandbox(setup="sandboxes/setup.sh")
    declared = {
        "chat-1": Bridge.sandbox,
        "browser-1": BrowserSession.sandbox,
        "workflow-1": workflow_sandbox,
    }
    lookup = AsyncMock(return_value=SimpleNamespace(status="available"))
    monkeypatch.setattr(doctor, "get_declared_sandboxes", lambda extra: declared)
    monkeypatch.setattr(doctor, "sandbox_client", SimpleNamespace(get_template=lookup))
    settings = make_settings(
        tmp_path,
        sandbox={
            "service_url": "http://drukbox",
            "machines": {"standard": {"provider": "exe"}, "remote": {"provider": "e2b"}},
            "machine": "remote",
        },
    )
    monkeypatch.setattr("druks.sandbox.datastructures.get_settings", lambda: settings)

    results = await doctor.check_declared_sandboxes(settings)

    assert [call.kwargs["provider"] for call in lookup.await_args_list] == [
        "e2b",
        "docker",
        "e2b",
    ]
    assert "sandboxes/setup.sh on e2b" in results[2].detail


async def test_run_checks_covers_all_check_names(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)

    results = await doctor.run_checks(settings)

    # Installed apps contribute their own checks alongside the platform's.
    assert {result.name for result in results} >= {
        "webhook_ingress",
        "github_identity",
        "installations",
        "app_permissions",
        "app_webhook",
        "software_factory:settings",
        "software_factory:review_identity",
        "anthropic_credentials",
        "openai_credentials",
        "data_dir",
        "database",
        "migrations",
        "redis",
        "drukbox",
        "capability_modules",
    }


def test_logins_pending_when_not_connected(tmp_path: Path) -> None:
    # No subscription rows committed => every provider reads as not connected.
    settings = make_settings(tmp_path)

    result = _named(doctor.check_provider_credentials(settings), "openai_credentials")

    assert not result.ok
    assert result.pending
    assert "not connected" in result.detail


def test_login_check_expired() -> None:
    # An expired token is a genuine fault (runs would fail), not pending setup.
    past = datetime.now(UTC) - timedelta(hours=1)
    result = doctor._credentials_check("anthropic", connected=True, expires_at=past)
    assert not result.ok
    assert not result.pending
    assert "expired" in result.detail


def test_login_check_reports_the_shared_key_as_shared() -> None:
    # A key alone is enough to run on; with a subscription it is noted beside it.
    key_only = doctor._credentials_check(
        "anthropic", connected=False, expires_at=None, key_set_by="ops@example.com"
    )
    assert key_only.ok
    assert not key_only.pending
    assert key_only.detail == "no subscription; API key set by ops@example.com"

    both = doctor._credentials_check(
        "anthropic", connected=True, expires_at=None, key_set_by="ops@example.com"
    )
    assert both.detail == "connected; API key set by ops@example.com"


def test_login_check_connected() -> None:
    future = datetime.now(UTC) + timedelta(hours=6)
    result = doctor._credentials_check("anthropic", connected=True, expires_at=future)
    assert result.ok
    assert "connected" in result.detail


def test_webhook_ingress_passes_on_druks_401(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        doctor.httpx,
        "post",
        lambda url, content, timeout: httpx.Response(401),
    )
    settings = make_settings(tmp_path, urls={"webhook_host": "hooks.example.com"})

    result = doctor.check_webhook_ingress(settings)

    assert result.ok


def test_webhook_ingress_fails_on_foreign_404(tmp_path: Path, monkeypatch) -> None:
    """The wildcard-DNS incident: a proxy that doesn't know the host
    answers 404 and the delivery never reaches druks."""
    monkeypatch.setattr(
        doctor.httpx,
        "post",
        lambda url, content, timeout: httpx.Response(404, headers={"server": "nginx"}),
    )
    settings = make_settings(tmp_path, urls={"webhook_host": "hooks.example.com"})

    result = doctor.check_webhook_ingress(settings)

    assert not result.ok
    assert "nginx" in result.detail


def test_print_results_returns_nonzero_on_any_failure(tmp_path: Path, capsys) -> None:
    results = [
        doctor.CheckResult(name="a", ok=True, detail="ok"),
        doctor.CheckResult(name="b", ok=False, detail="broken"),
    ]

    exit_code = doctor.print_results(results)

    assert exit_code == 1
    captured = capsys.readouterr()
    assert "✗" in captured.out
    assert "1 check(s) failed" in captured.out


def test_print_results_returns_zero_when_all_pass(capsys) -> None:
    results = [doctor.CheckResult(name="a", ok=True, detail="ok")]

    exit_code = doctor.print_results(results)

    assert exit_code == 0
    assert "all checks passed" in capsys.readouterr().out


def test_print_results_pending_does_not_fail(capsys) -> None:
    # A healthy fresh box: everything green except unconnected harnesses, which
    # are pending operator setup — the command still exits 0.
    results = [
        doctor.CheckResult(name="database", ok=True, detail="reachable"),
        doctor.CheckResult(
            name="claude_credentials", ok=False, pending=True, detail="not connected"
        ),
    ]

    exit_code = doctor.print_results(results)

    assert exit_code == 0
    captured = capsys.readouterr()
    assert "○" in captured.out
    assert "1 item(s) pending operator setup" in captured.out


def test_print_results_fails_on_a_genuine_fault_alongside_pending(capsys) -> None:
    results = [
        doctor.CheckResult(name="database", ok=False, detail="unreachable"),
        doctor.CheckResult(
            name="claude_credentials", ok=False, pending=True, detail="not connected"
        ),
    ]

    exit_code = doctor.print_results(results)

    assert exit_code == 1
    captured = capsys.readouterr()
    assert "1 check(s) failed" in captured.out
    assert "1 pending" in captured.out


MCP_CALL = [
    "sh",
    "-c",
    'curl -sS -o /dev/null -w "%{http_code}" -X POST '
    '-H "Authorization: Bearer $DRUKS_DOCTOR_KEY" https://druks.internal/mcp',
]


def _fake_sandbox_client(
    monkeypatch: pytest.MonkeyPatch,
    *,
    reattach_fails: bool = False,
    missing_command: str | None = None,
    mcp_answer: SimpleNamespace | None = None,
) -> list[object]:
    """Async-context-manager stubs mirroring acquire/attach/release. The box's
    /mcp answers 401 unless ``mcp_answer`` says otherwise."""
    settings = get_settings()
    sandbox = settings.sandbox.model_copy(update={"proxy_url": "http://172.17.0.1:8880"})
    monkeypatch.setattr(
        "druks.settings._settings", settings.model_copy(update={"sandbox": sandbox})
    )

    class _FakeSandbox:
        id = "host-doc"

        def __init__(self, connection: str) -> None:
            self.connection = connection

        async def exec(self, argv: list[str], timeout: float) -> SimpleNamespace:
            calls.append((self.connection, argv, timeout))
            if argv == MCP_CALL:
                return mcp_answer or SimpleNamespace(returncode=0, stdout="401", stderr="")
            command_missing = missing_command is not None and argv == [
                "sh",
                "-c",
                f"command -v {missing_command}",
            ]
            return SimpleNamespace(
                returncode=1 if command_missing else 0,
                stdout="" if command_missing else "/usr/bin/tool\n",
                stderr="missing\n" if command_missing else "",
            )

    calls: list[object] = []

    class _FakeClient:
        @asynccontextmanager
        async def acquire(self, *, machine, template, secrets):
            calls.append(("acquire", machine, template, secrets))
            yield _FakeSandbox("acquire")

        @asynccontextmanager
        async def attach(self, *, host_id):
            calls.append(f"attach:{host_id}")
            if reattach_fails:
                raise TimeoutError("dial timed out")
            yield _FakeSandbox("reattach")

        async def release(self, *, host_id):
            calls.append(f"release:{host_id}")

    monkeypatch.setattr(doctor, "sandbox_client", _FakeClient())
    monkeypatch.setattr(doctor, "get_template_id", AsyncMock(return_value="toolchain-template"))
    return calls


async def test_sandbox_e2e_not_configured_is_ok(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, sandbox={"service_url": ""})

    result = await doctor.check_sandbox_e2e(settings)

    assert result.ok
    assert result.detail == "not configured"


async def test_sandbox_e2e_exercises_dial_and_reattach(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _fake_sandbox_client(monkeypatch)
    settings = make_settings(
        tmp_path,
        sandbox={
            "service_url": "http://127.0.0.1:8780",
            "machines": {"standard": {"provider": "exe"}, "remote": {"provider": "e2b"}},
            "machine": "remote",
        },
    )
    monkeypatch.setattr("druks.sandbox.datastructures.get_settings", lambda: settings)

    results = await doctor.check_sandbox_e2e(settings)

    assert [result.name for result in results] == [
        "sandbox_e2e",
        "sandbox_binary:claude",
        "sandbox_binary:codex",
        "sandbox_binary:opencode",
        "sandbox_binary:pi",
        "sandbox_mcp",
    ]
    assert all(result.ok for result in results)
    # The box holds the probe's key as a placeholder for the /mcp host, as it holds
    # a chat's key.
    probe_key = Secret(
        "doctor",
        host="druks.internal",
        auth_variable="DRUKS_DOCTOR_KEY",
        auth_header="Authorization",
        auth_prefix="Bearer ",
    )
    # The check's box is an agent's box: the default machine, and the template of the agent
    # toolchain.
    doctor.get_template_id.assert_awaited_once_with(Workflow.sandbox, wait=False)
    assert _named(results, "sandbox_e2e").detail.endswith("host host-doc on e2b")
    assert calls == [
        ("acquire", Machine(provider="e2b"), "toolchain-template", {"druks_doctor": probe_key}),
        ("acquire", ["echo", "doctor"], 30.0),
        ("acquire", ["sh", "-c", "command -v claude"], 30.0),
        ("acquire", ["sh", "-c", "command -v codex"], 30.0),
        ("acquire", ["sh", "-c", "command -v opencode"], 30.0),
        ("acquire", ["sh", "-c", "command -v pi"], 30.0),
        ("acquire", MCP_CALL, 30.0),
        "attach:host-doc",
        ("reattach", ["echo", "doctor"], 30.0),
        "release:host-doc",
    ]


async def test_sandbox_e2e_reports_a_missing_harness_binary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _fake_sandbox_client(monkeypatch, missing_command="codex")
    settings = make_settings(tmp_path, sandbox={"service_url": "http://127.0.0.1:8780"})

    results = await doctor.check_sandbox_e2e(settings)

    assert _named(results, "sandbox_binary:claude").ok
    assert not _named(results, "sandbox_binary:codex").ok
    assert ("acquire", ["sh", "-c", "command -v codex"], 30.0) in calls


async def test_sandbox_e2e_fails_when_the_box_cannot_reach_mcp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    refused = "curl: (56) CONNECT tunnel failed, response 403"
    _fake_sandbox_client(
        monkeypatch, mcp_answer=SimpleNamespace(returncode=56, stdout="000", stderr=refused)
    )
    settings = make_settings(tmp_path, sandbox={"service_url": "http://127.0.0.1:8780"})

    results = await doctor.check_sandbox_e2e(settings)

    assert _named(results, "sandbox_e2e").ok
    assert not _named(results, "sandbox_mcp").ok
    assert (
        _named(results, "sandbox_mcp").detail
        == f"https://druks.internal/mcp from the box: {refused}"
    )


async def test_sandbox_e2e_failure_names_the_phase_and_releases(
    tmp_path: Path, monkeypatch
) -> None:
    """A reattach failure is the bug class worth this check — the error
    surfaces in the detail, and the VM must still be released."""
    calls = _fake_sandbox_client(monkeypatch, reattach_fails=True)
    settings = make_settings(tmp_path, sandbox={"service_url": "http://127.0.0.1:8780"})

    result = await doctor.check_sandbox_e2e(settings)

    assert not result.ok
    assert "dial timed out" in result.detail
    assert "release:host-doc" in calls


async def test_run_checks_includes_sandbox_e2e_only_when_flagged(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, sandbox={"service_url": ""})

    default = {r.name for r in await doctor.run_checks(settings)}
    flagged = {r.name for r in await doctor.run_checks(settings, sandbox=True)}

    assert "sandbox_e2e" not in default
    assert "sandbox_e2e" in flagged
