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
from druks.models import Base
from druks.registry import app_registry, event_fields, get_app, webhook_registry
from druks.services import Service
from druks.settings import Settings, configure_settings
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError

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
    tables = set(Base.metadata.tables)
    yield folder
    restore_apps()
    for name in set(Base.metadata.tables) - tables:
        Base.metadata.remove(Base.metadata.tables[name])
    for name in [name for name in sys.modules if name.startswith("druks_manifest_")]:
        del sys.modules[name]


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


RECORDS = """
records:
  - name: Peer
    fields:
      - name: repo
        type: repository
        key: true
      - name: title
        type: text
      - name: profile
        type: markdown
      - name: handle
        type: slug
      - name: stage
        type: text
        choices: [new, known]
      - name: score
        type: number
      - name: active
        type: boolean
      - name: due
        type: time
      - name: product
        type: Product
      - name: account
        type: gmail
      - name: tags
        type: text
        many: true
      - name: features
        type: Feature
        many: true
  - name: Product
    fields:
      - name: name
        type: slug
        key: true
  - name: Feature
    fields:
      - name: title
        type: text
        key: true
workflows:
  - name: compare_peer
    record: Peer
    steps:
      - name: compare
        run: "true"
"""


async def load_records(manifests, session, name):
    """Load an App file named ``name`` with the records above, make its tables, and
    give the module that holds its classes. Each test takes a name of its own,
    because Python keeps a class after the test."""

    class Gmail(Service):
        pass

    (manifests / f"{name}.yaml").write_text(APP_FILE.replace("peer_tracker", name) + RECORDS)
    loader.load_installed_apps()
    tables = [table for table in Base.metadata.tables.values() if table.name.startswith(name)]
    connection = await session.connection()
    await connection.run_sync(lambda sync: Base.metadata.create_all(sync, tables=tables))
    return sys.modules[f"druks_manifest_{name}.manifest"]


async def test_each_record_of_an_app_file_is_a_table_with_a_column_for_each_field(
    manifests, declared_services, druks_db
):
    await load_records(manifests, druks_db, "record_columns")

    def read_tables(sync):
        inspector = inspect(sync)
        return {
            table: {
                column["name"]: (str(column["type"]), column["nullable"])
                for column in inspector.get_columns(f"record_columns_{table}")
            }
            for table in ("peer", "product", "feature")
        }, inspector.get_check_constraints("record_columns_peer")

    tables, checks = await (await druks_db.connection()).run_sync(read_tables)

    assert tables == {
        "peer": {
            "id": ("INTEGER", False),
            "created_at": ("TIMESTAMP", False),
            "updated_at": ("TIMESTAMP", False),
            "repo": ("VARCHAR", False),
            "title": ("VARCHAR", True),
            "profile": ("VARCHAR", True),
            "handle": ("VARCHAR", True),
            "stage": ("VARCHAR", True),
            "score": ("NUMERIC", True),
            "active": ("BOOLEAN", True),
            "due": ("TIMESTAMP", True),
            "product": ("INTEGER", True),
            "account": ("VARCHAR", True),
            "tags": ("JSONB", True),
        },
        "product": {"id": ("INTEGER", False), "name": ("VARCHAR", False)},
        "feature": {
            "id": ("INTEGER", False),
            "peer_id": ("INTEGER", False),
            "title": ("VARCHAR", False),
        },
    }
    assert not checks


async def test_a_row_of_a_record_reads_by_its_key_and_no_second_row_takes_the_key(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "record_keys")
    await records.Peer.create(repo="getdruks/druks", score=12)
    await records.Peer.create(repo="getdruks/drukbox", score=1.5)
    druks_db.expire_all()

    peer = await records.Peer.get(repo="getdruks/druks")
    other = await records.Peer.get(repo="getdruks/drukbox")

    assert str(peer) == "getdruks/druks"
    assert [repr(peer.score), repr(other.score)] == ["12", "1.5"]
    with pytest.raises(IntegrityError):
        await records.Peer.create(repo="getdruks/druks")


async def test_two_owner_rows_each_hold_a_listed_row_with_one_key(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "record_owners")
    druks = await records.Peer.create(repo="getdruks/druks")
    drukbox = await records.Peer.create(repo="getdruks/drukbox")

    await records.Feature.create(peer_id=druks.id, title="Sandboxes")
    await records.Feature.create(peer_id=drukbox.id, title="Sandboxes")

    with pytest.raises(IntegrityError):
        await records.Feature.create(peer_id=druks.id, title="Sandboxes")


def test_a_record_cannot_take_the_name_of_a_subject_of_an_installed_python_app(manifests):
    path = manifests / "notebook.yaml"
    path.write_text(
        APP_FILE.replace("peer_tracker", "notebook")
        + textwrap.dedent("""
            records:
              - name: Note
                fields:
                  - name: title
                    type: text
                    key: true
        """)
    )

    with pytest.raises(ManifestError) as refused:
        loader.load_installed_apps()

    assert str(refused.value) == (
        f"{path}: records.0.name: The Python app 'field_notes' has a subject of the type "
        "'note'. A record cannot take that name. Give the record another name."
    )
