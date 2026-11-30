import sys
import textwrap
from importlib.metadata import EntryPoint

import pytest
from conftest import snapshot_apps
from druks.accounts.dependencies import current_account
from druks.accounts.enums import Role
from druks.accounts.models import Account
from druks.apps import loader
from druks.manifests.exceptions import ManifestError
from druks.registry import app_registry, event_fields, get_app, webhook_registry
from druks.settings import Settings, configure_settings
from fastapi import FastAPI
from fastapi.testclient import TestClient

APP_FILE = """
apiVersion: druks/v1
kind: App
name: peer_tracker
icon: binoculars
description: Follows what each peer ships.
"""


@pytest.fixture
def manifests(tmp_path, tmp_data_dir, registered_apps):
    """The manifests folder of an installation whose data directory is the test's."""
    folder = tmp_path / "manifests"
    folder.mkdir()
    restore_apps = snapshot_apps()
    yield folder
    restore_apps()


def test_an_app_file_in_the_manifests_folder_is_an_app(manifests):
    (manifests / "peer-tracker.yaml").write_text(APP_FILE)

    loader.load_installed_apps()

    app = get_app("peer_tracker")
    assert (app.icon, app.description) == ("binoculars", "Follows what each peer ships.")
    assert app.package == "druks_manifest_peer_tracker"
    assert not app.discover()
    assert not app.package_dir()


def test_the_web_app_mounts_the_app_of_an_app_file(manifests):
    (manifests / "peer-tracker.yaml").write_text(APP_FILE)
    loader.load_installed_apps()
    api = FastAPI()

    loader.load(api)

    api.dependency_overrides[current_account] = lambda: Account(role=Role.ADMIN)
    assert TestClient(api).get("/api/peer_tracker/pages").status_code == 200


def test_a_wrong_file_stops_the_load_and_the_error_names_the_file(manifests):
    path = manifests / "peer-tracker.yaml"
    path.write_text(APP_FILE + "colour: blue\n")

    with pytest.raises(ManifestError) as refused:
        loader.load_installed_apps()

    assert str(refused.value).startswith(f"{path}: colour: ")


def test_an_app_file_cannot_take_the_name_of_an_installed_python_app(manifests):
    path = manifests / "notes.yaml"
    path.write_text(APP_FILE.replace("peer_tracker", "field_notes"))

    with pytest.raises(ManifestError) as refused:
        loader.load_installed_apps()

    assert str(refused.value) == (
        f"{path}: name: An installed Python app has the name 'field_notes'. An App "
        "file cannot take it. Give the app of the file another name."
    )


def test_druks_toml_turns_off_an_app_file_and_the_check_still_reads_it(
    tmp_path, monkeypatch, manifests
):
    configuration = tmp_path / "druks.toml"
    configuration.write_text("[apps.peer_tracker]\nenabled = false\n")
    monkeypatch.setenv("DRUKS_CONFIG", str(configuration))
    configure_settings(Settings().model_copy(update={"data_dir": tmp_path}))
    path = manifests / "peer-tracker.yaml"
    path.write_text(APP_FILE)

    loader.load_installed_apps()

    assert "peer_tracker" not in app_registry
    path.write_text(APP_FILE + "colour: blue\n")
    with pytest.raises(ManifestError):
        loader.load_installed_apps()


@pytest.fixture
def pinger(tmp_path, monkeypatch):
    """An installed Python app whose webhook declares the event ``pinger.pinged``."""
    package = tmp_path / "druks_pinger"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "app.py").write_text(
        textwrap.dedent("""
            from druks.apps import App


            class Pinger(App):
                name = "pinger"
        """)
    )
    (package / "webhooks.py").write_text(
        textwrap.dedent("""
            from druks.webhooks import Webhook


            class Pings(Webhook):
                provider = "pinger"
                category = "pings"
                events = {"pinger.pinged": ["host"]}
        """)
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    entry = EntryPoint(name="pinger", value="druks_pinger.app:Pinger", group="druks.apps")
    monkeypatch.setattr(loader, "entry_points", lambda *, group: [entry])
    webhooks = dict(webhook_registry._items)
    declared = {name: set(fields) for name, fields in event_fields.items()}
    yield
    webhook_registry._items = webhooks
    event_fields.clear()
    event_fields.update(declared)
    for name in [name for name in sys.modules if name.startswith("druks_pinger")]:
        del sys.modules[name]


def test_an_app_file_listens_to_an_event_of_an_installed_python_app(manifests, pinger):
    (manifests / "peer-tracker.yaml").write_text(
        APP_FILE
        + textwrap.dedent("""
            records:
              - name: Ping
                fields:
                  - name: host
                    type: slug
                    key: true
                saves:
                  onEvent:
                    pinger.pinged: {}
        """)
    )

    loader.load_installed_apps()

    assert "peer_tracker" in app_registry
