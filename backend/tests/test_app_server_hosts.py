"""The app server as a host of Drukbox."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from drukbox_sdk import SandboxNotFoundError
from druks.app_server.install import hosts, secrets
from druks.settings import Settings
from druks.testing import make_settings


class Drukbox:
    """The calls of Druks to Drukbox, and one host that it holds."""

    def __init__(self, **connection: object) -> None:
        self.asked: dict = {}
        self.deleted: list[str] = []
        self.is_closed = False

    async def create_host(self, **host: object) -> SimpleNamespace:
        self.asked = host
        return SimpleNamespace(id="host-1")

    async def get_service(self, host_id: str) -> SimpleNamespace:
        return SimpleNamespace(http_host="127.0.0.1", http_port=32770)

    async def delete_host(self, host_id: str) -> None:
        self.deleted.append(host_id)
        if host_id == "gone":
            raise SandboxNotFoundError("no such host")

    async def renew_host(self, host_id: str, *, expires_at: datetime) -> None:
        self.renewed = (host_id, expires_at)

    async def aclose(self) -> None:
        self.is_closed = True


def get_settings(tmp_path) -> Settings:
    return make_settings(tmp_path, DRUKS_APP_SERVER_IMAGE="ghcr.io/getdruks/druks:v1")


async def test_a_new_app_server_holds_only_the_bearer_that_web_takes_for_its_secrets(
    tmp_path, monkeypatch
):
    drukbox = Drukbox()
    monkeypatch.setattr(hosts.drukbox_sdk, "SandboxAPI", lambda **connection: drukbox)
    settings = get_settings(tmp_path)

    app_server = await hosts.start_app_server(settings, "app-server-1", "0.16.0")

    # The address where Drukbox published the port of the service, and its host.
    assert app_server == {"url": "http://127.0.0.1:32770", "host_id": "host-1"}
    [bearer] = drukbox.asked["secrets"].values()
    assert bearer.value == secrets.get_app_server_token(settings, "app-server-1")
    assert not [value for value in drukbox.asked["env"].values() if "app-server-1" in value]
    assert drukbox.is_closed


async def test_drukbox_deletes_an_app_server_that_no_install_keeps(tmp_path, monkeypatch):
    drukbox = Drukbox()
    monkeypatch.setattr(hosts.drukbox_sdk, "SandboxAPI", lambda **connection: drukbox)
    settings = get_settings(tmp_path)

    app_server = await hosts.start_app_server(settings, "app-server-1", "0.16.0")

    assert drukbox.asked["expires_at"] < datetime.now(UTC) + timedelta(hours=1)

    await hosts.keep_app_server(settings, app_server)

    host_id, expires_at = drukbox.renewed
    assert host_id == app_server["host_id"]
    assert expires_at > datetime.now(UTC) + timedelta(days=365 * 50)


async def test_the_stop_of_an_app_server_deletes_its_host_and_takes_one_that_is_gone(
    tmp_path, monkeypatch
):
    drukbox = Drukbox()
    monkeypatch.setattr(hosts.drukbox_sdk, "SandboxAPI", lambda **connection: drukbox)

    for host_id in ("host-1", "gone"):
        await hosts.stop_app_server(get_settings(tmp_path), {"host_id": host_id})

    assert drukbox.deleted == ["host-1", "gone"]


async def test_an_app_server_whose_address_drukbox_does_not_give_is_deleted(tmp_path, monkeypatch):
    drukbox = Drukbox()

    async def fail(host_id: str) -> None:
        raise ConnectionError("no answer")

    monkeypatch.setattr(drukbox, "get_service", fail)
    monkeypatch.setattr(hosts.drukbox_sdk, "SandboxAPI", lambda **connection: drukbox)

    with pytest.raises(ConnectionError):
        await hosts.start_app_server(get_settings(tmp_path), "app-server-1", "0.16.0")

    assert drukbox.deleted == ["host-1"]
