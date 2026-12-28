"""The secrets of the apps box: the route of web that gives them, and the box that asks."""

import asyncio
import base64
import json
import os
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import yaml
from conftest import IDENTITY_HEADER, header_app
from druks.accounts.models import Account, PersonalAccessToken
from druks.apps_box import constants, database, startup
from druks.apps_box.client import BoxClient
from druks.apps_box.database import create_apps_database, get_login_name, set_login_password
from druks.apps_box.exceptions import BoxNotReachedError, SecretsRefusedError
from druks.apps_box.secrets import get_box_secret, get_token
from druks.database import create_engine_from_url
from druks.mcp.constants import PROXY_MCP_URL
from druks.settings import configure_settings
from druks.testing import asgi_client, make_settings, worker_name
from sqlalchemy import make_url, text
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column
from sqlalchemy_encrypted_field import EncryptedTextField, Secret
from test_apps_box import get_command, get_free_port

COMPOSE = Path(__file__).parents[2] / "deploy" / "compose.yaml"
KEYS = [base64.b64encode(bytes([number]) * 32).decode() for number in (1, 2)]
# The box runs in a process of its own, where no DNS answers the name of the proxy.
RUN_BOX = """\
import sys
from druks import cli
from druks.apps_box import constants

constants.SECRETS_URL = sys.argv.pop(1)
cli.main()
"""


@pytest.fixture
def apps_database(tmp_path, monkeypatch) -> Iterator[None]:
    """The apps database of ``make_settings``, with the login of the box. A test names it
    before ``druks_db``: the route changes the login in the transaction of ``druks_db``, and
    the login cannot go before that ends."""
    monkeypatch.setattr(database, "DRUKBOX_DATABASE", worker_name("box_test_drukbox"))
    settings = make_settings(tmp_path)
    core = create_engine_from_url(settings.database_url.get_secret_value())
    apps = create_engine_from_url(settings.apps_database_url.get_secret_value())
    name = apps.url.database

    def drop() -> None:
        with core.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.exec_driver_sql(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
            connection.exec_driver_sql(f"DROP ROLE IF EXISTS {get_login_name(name)}")

    drop()
    assert create_apps_database(core, apps)
    yield
    apps.dispose()
    drop()
    core.dispose()


async def _ask(tmp_path: Path, token: str, headers=None, **settings: object) -> httpx.Response:
    app = header_app(tmp_path, **settings)
    bearer = {"Authorization": f"Bearer {token}"}
    async with asgi_client(app) as client:
        return await client.get("/api/apps-box/secrets", headers=bearer | (headers or {}))


async def test_only_the_bearer_of_a_box_gets_secrets(apps_database, druks_db, tmp_path) -> None:
    token = get_token(make_settings(tmp_path), "box-1")
    account = await Account.get_or_create(druks_db, "admin@example.com")
    _, access_token = await PersonalAccessToken.create(
        druks_db, account_id=account.id, name="agent"
    )
    _, _, proof = token.partition(".")

    for wrong in ("", "box-1", f"{token}x", f"box-2.{proof}", access_token):
        answer = await _ask(tmp_path, wrong, {IDENTITY_HEADER: account.username})
        assert answer.status_code == 403, wrong
        assert answer.json()["detail"] == "Forbidden"

    answer = await _ask(tmp_path, token)
    assert answer.status_code == 200, answer.text
    assert answer.headers["cache-control"] == "no-store"


async def test_two_boxes_share_the_encryption_key_and_not_the_secret(
    apps_database, druks_db, tmp_path
) -> None:
    settings = make_settings(tmp_path)

    first, second = [
        (await _ask(tmp_path, get_token(settings, box_id))).json() for box_id in ("box-1", "box-2")
    ]

    assert set(first) == {"apps_box_secret", "database_url", "secrets_key"}
    assert first["apps_box_secret"] != second["apps_box_secret"]
    assert first["secrets_key"] == second["secrets_key"]
    assert first["secrets_key"] != settings.secrets_key.get_secret_value()


async def test_the_database_url_opens_the_apps_database_as_the_box(
    apps_database, druks_db, tmp_path
) -> None:
    settings = make_settings(tmp_path)
    core = create_engine_from_url(settings.database_url.get_secret_value())
    with core.begin() as connection:
        set_login_password(connection, settings)
    core.dispose()

    answer = await _ask(tmp_path, get_token(settings, "box-1"))

    box = create_engine_from_url(answer.json()["database_url"])
    name = make_url(settings.apps_database_url.get_secret_value()).database
    with box.connect() as connection:
        row = connection.execute(text("SELECT current_database(), current_user")).one()
    box.dispose()
    assert tuple(row) == (name, get_login_name(name))


@pytest.mark.parametrize(
    ("host", "dialed"),
    [("localhost", "172.17.0.1"), ("[::1]", "172.17.0.1"), ("db.example.com", "db.example.com")],
)
async def test_a_box_dials_a_loopback_database_at_the_address_of_the_host(
    apps_database, druks_db, tmp_path, host, dialed
) -> None:
    name = make_url(make_settings(tmp_path).apps_database_url.get_secret_value()).database

    answer = await _ask(
        tmp_path,
        get_token(make_settings(tmp_path), "box-1"),
        apps_database_url=f"postgresql+psycopg://core:core@{host}:5432/{name}",
        DRUKS_APPS_DATABASE_HOST="172.17.0.1",
    )

    assert make_url(answer.json()["database_url"]).host == dialed


async def test_an_installation_with_no_apps_database_gives_the_reason(druks_db, tmp_path) -> None:
    answer = await _ask(
        tmp_path,
        get_token(make_settings(tmp_path), "box-1"),
        apps_database_url="postgresql+psycopg://core:core@localhost/box_test_missing",
    )

    assert answer.status_code == 409
    assert "Druks has no apps database box_test_missing" in answer.json()["detail"]
    assert "Run the installer again" in answer.json()["detail"]


class _Base(DeclarativeBase):
    pass


class _Note(_Base):
    __tablename__ = "notes"

    id: Mapped[int] = mapped_column(primary_key=True)
    body: Mapped[Secret] = EncryptedTextField()


async def test_a_new_first_key_keeps_the_columns_readable_and_ends_the_old_bearer(
    apps_database, druks_db, tmp_path
) -> None:
    old = make_settings(tmp_path, secrets_key=KEYS[0])
    rotated = f"{KEYS[1]},{KEYS[0]}"
    new = make_settings(tmp_path, secrets_key=rotated)
    apps = create_engine_from_url(old.apps_database_url.get_secret_value())
    _Base.metadata.create_all(apps)

    def become_box(answer: httpx.Response) -> None:
        configure_settings(make_settings(tmp_path, secrets_key=answer.json()["secrets_key"]))

    become_box(await _ask(tmp_path, get_token(old, "box-1"), secrets_key=KEYS[0]))
    with Session(apps) as session:
        session.add(_Note(id=1, body="hello"))
        session.commit()

    refused = await _ask(tmp_path, get_token(old, "box-1"), secrets_key=rotated)
    assert refused.status_code == 403
    become_box(await _ask(tmp_path, get_token(new, "box-2"), secrets_key=rotated))
    with Session(apps) as session:
        assert session.get(_Note, 1).body.decrypt() == "hello"
    apps.dispose()


@pytest.fixture
def web() -> Iterator[SimpleNamespace]:
    """An address in place of the secrets proxy. It gives ``answers`` in their order, and keeps
    the bearer of each request."""
    served = SimpleNamespace(answers=[], bearers=[])

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            served.bearers.append(self.headers["Authorization"])
            status, body = served.answers.pop(0)
            self.send_response(status)
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def log_message(self, *_: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    served.url = f"http://127.0.0.1:{server.server_port}/api/apps-box/secrets"
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    yield served
    server.shutdown()
    thread.join()
    server.server_close()


def _start_box(folder: Path, web: SimpleNamespace, port: int, log: Path) -> subprocess.Popen:
    # These values of the environment are wrong, so a box that reads them does not serve.
    environment = os.environ | {
        "DRUKS_APPS_BOX_TOKEN": "box-1.placeholder",
        "DRUKS_APPS_BOX_SECRET": "of the environment",
        "DRUKS_SECRETS_KEY": "no key",
        "DRUKS_DATA_DIR": str(folder / "data"),
        "DRUKS_REDIS_URL": "redis://127.0.0.1:1/0",
    }
    command = [sys.executable, "-c", RUN_BOX, web.url, *get_command(port)[3:]]
    with log.open("w") as output:
        return subprocess.Popen(command, env=environment, stdout=output, stderr=output)


async def test_a_box_starts_with_the_secrets_of_web(tmp_path, web) -> None:
    secret = get_box_secret(make_settings(tmp_path), "box-1")
    values = {
        "apps_box_secret": secret,
        "database_url": "postgresql+psycopg://box:password-1@127.0.0.1:1/apps",
        "secrets_key": KEYS[0],
    }
    web.answers = [(502, {}), (200, values)]
    port, log = get_free_port(), tmp_path / "box.log"
    process = _start_box(tmp_path, web, port, log)
    try:
        url = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + 60
        while True:
            try:
                httpx.get(f"{url}/_druks/health")
                break
            except httpx.ConnectError:
                assert process.poll() is None and time.monotonic() < deadline, log.read_text()
                time.sleep(0.1)
        # The client refuses an answer that the box signed with another secret.
        with pytest.raises(BoxNotReachedError, match="no files"):
            await BoxClient(url, release="r1", secret=secret.encode()).check_setting(
                "probe.run", {}, "depth", 1
            )
    finally:
        process.terminate()
        process.wait(timeout=30)

    assert web.bearers == ["Bearer box-1.placeholder"] * 2
    for value in (secret, "password-1", KEYS[0]):
        assert value not in log.read_text()


@pytest.mark.parametrize(
    ("status", "reason"), [(403, "It answered 403."), (409, "It answered 409. Run the installer.")]
)
def test_a_box_stops_at_once_when_web_refuses(tmp_path, web, status, reason) -> None:
    web.answers = [(status, {"detail": "Run the installer."})]
    log = tmp_path / "box.log"

    process = _start_box(tmp_path, web, 1, log)

    assert process.wait(timeout=60) == 1
    assert log.read_text().splitlines()[-1].endswith(reason)
    assert "placeholder" not in log.read_text()
    assert len(web.bearers) == 1


async def test_a_box_that_reaches_no_web_gives_up(monkeypatch) -> None:
    monkeypatch.setattr(constants, "SECRETS_URL", f"http://127.0.0.1:{get_free_port()}/")
    monkeypatch.setattr(startup, "GIVE_UP_SECONDS", 0)

    with pytest.raises(SecretsRefusedError, match="cannot reach web"):
        await startup.fetch_secrets("box-1.placeholder")


async def test_a_box_ends_a_try_that_gets_no_answer(monkeypatch) -> None:
    monkeypatch.setattr(startup, "TRY_SECONDS", 0.1)
    monkeypatch.setattr(startup, "GIVE_UP_SECONDS", 0)
    with socket.create_server(("127.0.0.1", 0)) as silent:
        monkeypatch.setattr(
            constants, "SECRETS_URL", f"http://127.0.0.1:{silent.getsockname()[1]}/"
        )

        async with asyncio.timeout(2):
            with pytest.raises(SecretsRefusedError, match="cannot reach web"):
                await startup.fetch_secrets("box-1.placeholder")


def test_the_proxy_serves_the_tools_and_the_secrets() -> None:
    proxy = yaml.safe_load(COMPOSE.read_text())["services"]["drukbox-proxy"]
    routes = proxy["environment"]["SECRETS_PROXY_ROUTES"].split(",")

    served = {f"https://{route.partition('=')[0]}" for route in routes}

    assert served == {PROXY_MCP_URL, constants.SECRETS_URL}
