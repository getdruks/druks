import contextlib
import os
import shutil
import sys
import textwrap
from datetime import UTC, datetime
from importlib.metadata import EntryPoint, entry_points
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import ANY, AsyncMock

import httpx
import pytest
from druks import cli, exceptions, ui
from druks.accounts.context import current_account_id
from druks.accounts.dependencies import current_account
from druks.accounts.enums import Role
from druks.accounts.models import Account
from druks.agents.models import Agent
from druks.api import artifacts, runs, subjects
from druks.api.dependencies import SessionDep
from druks.apps import loader
from druks.chat.enums import ConversationKind, ConversationSource
from druks.chat.models import Conversation
from druks.core.apis.exceptions import GitHubAppNotInstalledError
from druks.core.services import Github
from druks.durable.dbos_state import workflow_status
from druks.durable.models import Artifact, Run
from druks.events.models import Event
from druks.exceptions import ObjectNotFound, PermissionDenied
from druks.manifests.check import check_manifests
from druks.manifests.exceptions import ManifestError, TableChangeError, TableMismatchError
from druks.manifests.tables import change_file_tables, check_file_tables, list_table_changes
from druks.mcp.gateway import routes as gateway
from druks.mcp.server import create_mcp_app
from druks.models import Base
from druks.notifications import routes as notification_routes
from druks.notifications.exceptions import AnswerNotAllowedError
from druks.notifications.models import Notification
from druks.notifications.services import get_run_card, validate_in_app_answer
from druks.registry import (
    app_registry,
    event_fields,
    get_app,
    get_instruction,
    get_workflow,
    iter_instructions,
    iter_workflows,
    service_registry,
    webhook_registry,
)
from druks.schedules.models import Schedule
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.services import Service, auth
from druks.settings import Settings, configure_settings
from druks.teams.models import Team
from druks.testing import asgi_client, configure_app_for_test, make_settings, seed_call, seed_run
from fastapi import FastAPI
from fastapi.testclient import TestClient
from githubkit.exception import RequestFailed
from githubkit.response import Response
from pydantic import ValidationError
from sqlalchemy import delete, func, insert, inspect, select, text, update
from sqlalchemy.exc import IntegrityError


def declare_gmail():
    """Declare the service Gmail, which people sign in to, so a field can be typed with it."""

    class Gmail(Service):
        class Authentication(auth.Authentication):
            sign_in = auth.SignIn(
                authorization_endpoint="https://accounts.google.com/o/oauth2/v2/auth",
                token_endpoint="https://oauth2.googleapis.com/token",
                identity_endpoint="https://openidconnect.googleapis.com/v1/userinfo",
                identity_key="sub",
                app_file_scopes=("https://www.googleapis.com/auth/gmail.modify",),
            )


APP_FILE = """
apiVersion: druks/v1
kind: App
name: peer_tracker
icon: binoculars
description: Follows what each peer ships.
"""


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


def test_the_check_command_refuses_the_name_of_an_installed_python_app(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "notes.yaml"
    path.write_text(APP_FILE.replace("peer_tracker", "field_notes"))
    monkeypatch.setattr(sys, "argv", ["druks", "check", "manifest", str(path)])

    with pytest.raises(SystemExit) as exited:
        cli.main()

    assert str(exited.value.code) == (
        f"druks check manifest:\n{path}: name: An installed Python app has the name "
        "'field_notes'. An App file cannot take it. Give the app of the file another name."
    )


def test_an_app_file_cannot_take_the_name_workflows(manifests):
    path = manifests / "workflows.yaml"
    path.write_text(APP_FILE.replace("peer_tracker", "workflows"))

    with pytest.raises(ManifestError) as refused:
        loader.load_installed_apps()

    assert str(refused.value) == (
        f"{path}: name: An app cannot take the name 'workflows'. Druks keeps that name "
        "for its own routes. Give the app another name."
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


PINGS = """
records:
  - name: Ping
    fields:
      - name: host
        type: slug
        key: true
    saves:
      onEvent:
        pinger.pinged: {}
"""


def test_an_app_file_listens_to_an_event_of_an_installed_python_app(manifests, pinger):
    (manifests / "peer-tracker.yaml").write_text(APP_FILE + PINGS)

    loader.load_installed_apps()

    assert "peer_tracker" in app_registry


def test_the_command_reads_the_events_of_the_apps_that_the_installation_enables(
    manifests, pinger, monkeypatch, capsys
):
    builtin = [
        entry for entry in entry_points(group="druks.apps") if entry.name in ("core", "chat")
    ]
    installed = [*builtin, *loader.entry_points(group="druks.apps")]
    monkeypatch.setattr(loader, "entry_points", lambda *, group: installed)
    path = manifests / "peer-tracker.yaml"
    path.write_text(APP_FILE + PINGS)
    monkeypatch.setattr(sys, "argv", ["druks", "check", "manifest", str(path)])

    cli.main()

    assert capsys.readouterr().out == f"{path}: ok\n"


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
      - name: features
        type: Feature
        many: true
  - name: Feature
    fields:
      - name: title
        type: text
        key: true
  - name: Inbox
    fields:
      - name: account
        type: gmail
        key: true
workflows:
  - name: compare_peer
    record: Peer
    steps:
      - name: compare
        run: "true"
"""


async def load_records(manifests, session, name, records=RECORDS, change_tables=True):
    """Load an App file named ``name`` with ``records``, bring its tables to the file as
    ``druks init-db`` does unless ``change_tables`` is false, and give the module that
    holds its classes. A second call with other records changes the file. Each test
    takes a name of its own, because Python keeps a class after the test."""

    if "gmail" not in service_registry:
        declare_gmail()
    # Each run of druks init-db is a new process, which knows no table of the file yet.
    for table in [
        table for table in Base.metadata.tables.values() if table.name.startswith(f"{name}_")
    ]:
        Base.metadata.remove(table)
    (manifests / f"{name}.yaml").write_text(APP_FILE.replace("peer_tracker", name) + records)
    loader.load_installed_apps()
    if change_tables:
        connection = await session.connection()
        await connection.run_sync(change_file_tables)
    return sys.modules[f"druks_manifest_{name}.manifest"]


async def test_each_record_of_an_app_file_is_a_table_with_a_column_for_each_field(
    manifests, declared_services, druks_db
):
    await load_records(manifests, druks_db, "record_columns")

    def read_tables(sync):
        inspector = inspect(sync)
        return (
            {
                table: {
                    column["name"]: (str(column["type"]), column["nullable"])
                    for column in inspector.get_columns(f"record_columns_{table}")
                }
                for table in ("peer", "product", "feature", "inbox")
            },
            inspector.get_check_constraints("record_columns_peer"),
            [
                (key["constrained_columns"], key["referred_table"], key["options"])
                for key in inspector.get_foreign_keys("record_columns_inbox")
            ],
        )

    tables, checks, inbox_links = await (await druks_db.connection()).run_sync(read_tables)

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
            "tags": ("JSONB", True),
        },
        "product": {"id": ("INTEGER", False), "name": ("VARCHAR", False)},
        "feature": {
            "id": ("INTEGER", False),
            "_peer_id": ("INTEGER", True),
            "_product_id": ("INTEGER", True),
            "title": ("VARCHAR", False),
        },
        "inbox": {"id": ("INTEGER", False), "account": ("VARCHAR", False)},
    }
    assert not checks
    assert inbox_links == [(["account"], "vault", {"ondelete": "CASCADE"})]


async def add_row(session, record, values):
    """Write a row by the names of the fields, through the table of the record."""
    table = record.__table__
    return await session.scalar(insert(table).values(values).returning(table.c.id))


async def test_a_row_of_a_record_reads_by_its_key_and_no_second_row_takes_the_key(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "record_keys")
    await add_row(druks_db, records.Peer, {"repo": "getdruks/druks", "score": 12})
    await add_row(druks_db, records.Peer, {"repo": "getdruks/drukbox", "score": 1.5})
    repo = records.Peer.__table__.c.repo

    peer = await druks_db.scalar(select(records.Peer).where(repo == "getdruks/druks"))
    scores = await druks_db.scalars(select(records.Peer.__table__.c.score).order_by(repo))

    assert str(peer) == "getdruks/druks"
    assert [repr(score) for score in scores] == ["1.5", "12"]
    with pytest.raises(IntegrityError):
        await add_row(druks_db, records.Peer, {"repo": "getdruks/druks"})


ATTRIBUTE_NAMES = """
records:
  - name: Peer
    fields:
      - {name: repo, type: repository, key: true}
      - {name: identity, type: text}
      - {name: subject_type, type: text}
      - {name: get_summary, type: text}
      - {name: list_summaries, type: text}
      - {name: metadata, type: text}
      - {name: session, type: text}
      - {name: features, type: Feature, many: true}
  - name: Feature
    fields:
      - {name: title, type: text, key: true}
      - {name: peer_id, type: text}
workflows:
  - name: compare_peer
    record: Peer
    steps:
      - {name: compare, run: "true"}
"""


async def test_a_field_takes_the_name_of_an_attribute_of_a_record_of_druks(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "attribute_names", ATTRIBUTE_NAMES)
    values = {
        "repo": "getdruks/druks",
        "identity": "the identity",
        "subject_type": "the subject type",
        "get_summary": "the summary",
        "list_summaries": "the summaries",
        "metadata": "the metadata",
        "session": "the session",
    }
    peer_id = await add_row(druks_db, records.Peer, values)
    await add_row(
        druks_db,
        records.Feature,
        {"_peer_id": peer_id, "title": "Sandboxes", "peer_id": "the peer"},
    )

    peer = await druks_db.scalar(select(records.Peer))
    row = (await druks_db.execute(select(records.Peer.__table__))).mappings().one()
    feature = (await druks_db.execute(select(records.Feature.__table__))).mappings().one()

    assert {name: row[name] for name in values} == values
    assert feature["peer_id"] == "the peer"
    assert peer.identity == {"type": "peer", "id": peer_id}
    assert peer.get_summary().key == "getdruks/druks"


async def test_two_owner_rows_each_hold_a_listed_row_with_one_key(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "record_owners")
    druks = await add_row(druks_db, records.Peer, {"repo": "getdruks/druks"})
    drukbox = await add_row(druks_db, records.Peer, {"repo": "getdruks/drukbox"})

    await add_row(druks_db, records.Feature, {"_peer_id": druks, "title": "Sandboxes"})
    await add_row(druks_db, records.Feature, {"_peer_id": drukbox, "title": "Sandboxes"})

    with pytest.raises(IntegrityError):
        await add_row(druks_db, records.Feature, {"_peer_id": druks, "title": "Sandboxes"})


async def test_two_records_list_one_record_and_each_owner_row_holds_one_row_of_a_key(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "two_owners")
    peer = await add_row(druks_db, records.Peer, {"repo": "getdruks/druks"})
    product = await add_row(druks_db, records.Product, {"name": "druks"})

    await add_row(druks_db, records.Feature, {"_peer_id": peer, "title": "Sandboxes"})
    await add_row(druks_db, records.Feature, {"_product_id": product, "title": "Sandboxes"})

    with pytest.raises(IntegrityError):
        await add_row(druks_db, records.Feature, {"_product_id": product, "title": "Sandboxes"})


TRACKED = """
records:
  - name: Peer
    fields:
      - {name: repo, type: repository, key: true}
      - {name: website, type: text}
      - {name: score, type: number}
      - {name: stage, type: text}
      - {name: team, type: Team}
  - name: Team
    fields:
      - {name: name, type: slug, key: true}
  - name: Product
    fields:
      - {name: name, type: slug, key: true}
"""


def read_columns(sync, table):
    return {
        column["name"]: (str(column["type"]), column["nullable"])
        for column in inspect(sync).get_columns(table)
    }


async def test_init_db_makes_a_table_for_a_new_record_and_a_column_for_a_new_field(
    manifests, declared_services, druks_db
):
    await load_records(manifests, druks_db, "new_parts", TRACKED)

    await load_records(
        manifests,
        druks_db,
        "new_parts",
        TRACKED.replace("{name: stage, type: text}", "{name: notes, type: markdown}")
        + "  - name: Feature\n    fields:\n      - {name: title, type: text, key: true}\n",
    )

    connection = await druks_db.connection()
    peer = await connection.run_sync(read_columns, "new_parts_peer")
    feature = await connection.run_sync(read_columns, "new_parts_feature")
    assert peer["notes"] == ("VARCHAR", True)
    assert peer["stage"] == ("VARCHAR", True)
    assert feature == {"id": ("INTEGER", False), "title": ("VARCHAR", False)}


async def test_a_record_with_the_name_of_a_model_of_druks_keeps_its_table_and_subject_type(
    manifests, declared_services, druks_db
):
    records = await load_records(
        manifests,
        druks_db,
        "model_names",
        TRACKED
        + "workflows:\n  - name: welcome_team\n    record: Team\n    steps:\n"
        + '      - {name: welcome, run: "true"}\n',
    )

    assert [
        mapper.class_ for mapper in Base.registry.mappers if mapper.class_.__name__ == "Team"
    ] == [Team]
    assert records.Team.__table__.name == "model_names_team"
    assert records.Team.subject_type == "team"
    assert records.Peer.__table__.name == "model_names_peer"


async def test_a_removed_field_keeps_its_column_and_its_data_and_each_run_names_it(
    manifests, declared_services, druks_db, caplog
):
    records = await load_records(manifests, druks_db, "kept_column", TRACKED)
    await add_row(druks_db, records.Peer, {"repo": "getdruks/druks", "website": "druks.ai"})
    without_website = TRACKED.replace(
        "      - {name: website, type: text}\n", "      - {name: notes, type: text}\n"
    )

    caplog.set_level("INFO", logger="druks.manifests.tables")
    await load_records(manifests, druks_db, "kept_column", without_website)
    await load_records(manifests, druks_db, "kept_column", without_website)

    website = await druks_db.scalar(text("SELECT website FROM kept_column_peer"))
    assert website == "druks.ai"
    assert caplog.messages == 2 * [
        "The App file 'kept_column' gives the record 'Peer' no column 'website'. Druks "
        "keeps the column 'website' of the table 'kept_column_peer' with its data."
    ]


async def test_a_removed_link_field_keeps_its_link_to_the_other_record(
    manifests, declared_services, druks_db
):
    await load_records(manifests, druks_db, "kept_link", TRACKED)

    await load_records(
        manifests,
        druks_db,
        "kept_link",
        TRACKED.replace("      - {name: team, type: Team}\n", ""),
    )

    links = await (await druks_db.connection()).run_sync(
        lambda sync: inspect(sync).get_foreign_keys("kept_link_peer")
    )
    assert [(link["constrained_columns"], link["referred_table"]) for link in links] == [
        (["team"], "kept_link_team")
    ]


async def test_a_kept_table_of_an_app_belongs_to_no_app_with_a_shorter_name(
    manifests, declared_services, druks_db, caplog
):
    vendor = (
        "records:\n  - name: Vendor\n    fields:\n      - {name: name, type: slug, key: true}\n"
    )
    contract = "  - name: Contract\n    fields:\n      - {name: code, type: slug, key: true}\n"
    longer = manifests / "shared_prefix_more.yaml"
    longer.write_text(APP_FILE.replace("peer_tracker", "shared_prefix_more") + vendor + contract)
    await load_records(manifests, druks_db, "shared_prefix", TRACKED)
    longer.write_text(APP_FILE.replace("peer_tracker", "shared_prefix_more") + vendor)

    caplog.set_level("INFO", logger="druks.manifests.tables")
    await load_records(manifests, druks_db, "shared_prefix", TRACKED)

    assert caplog.messages == [
        "The App file 'shared_prefix_more' has no record for the table "
        "'shared_prefix_more_contract'. Druks keeps the table with its data."
    ]


async def test_a_row_fits_after_its_key_field_left_the_file(manifests, declared_services, druks_db):
    records = await load_records(manifests, druks_db, "kept_key", TRACKED)
    await add_row(druks_db, records.Peer, {"repo": "getdruks/druks", "website": "druks.ai"})

    records = await load_records(
        manifests,
        druks_db,
        "kept_key",
        TRACKED.replace("      - {name: repo, type: repository, key: true}\n", "").replace(
            "{name: website, type: text}", "{name: website, type: text, key: true}"
        ),
    )
    await add_row(druks_db, records.Peer, {"website": "drukbox.dev"})
    # The file no longer names the column, so only SQL writes it.
    await druks_db.execute(
        text("INSERT INTO kept_key_peer (repo, website) VALUES ('getdruks/druks', 'example.com')")
    )

    assert await druks_db.scalar(text("SELECT count(*) FROM kept_key_peer")) == 3


async def test_a_new_key_field_takes_the_unique_rule_from_the_old_key(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "moved_key", TRACKED)
    await add_row(druks_db, records.Peer, {"repo": "getdruks/druks", "website": "druks.ai"})

    records = await load_records(
        manifests,
        druks_db,
        "moved_key",
        TRACKED.replace("type: repository, key: true", "type: repository").replace(
            "{name: website, type: text}", "{name: website, type: text, key: true}"
        ),
    )
    await add_row(druks_db, records.Peer, {"repo": "getdruks/druks", "website": "druks.dev"})

    with pytest.raises(IntegrityError):
        await add_row(druks_db, records.Peer, {"website": "druks.ai"})


async def test_a_removed_record_keeps_its_table_and_each_run_names_it(
    manifests, declared_services, druks_db, caplog
):
    records = await load_records(manifests, druks_db, "kept_table", TRACKED)
    await add_row(druks_db, records.Product, {"name": "druks"})
    without_product = TRACKED.split("  - name: Product")[0]

    caplog.set_level("INFO", logger="druks.manifests.tables")
    await load_records(manifests, druks_db, "kept_table", without_product)
    await load_records(manifests, druks_db, "kept_table", without_product)

    assert await druks_db.scalar(text("SELECT name FROM kept_table_product")) == "druks"
    assert caplog.messages == 2 * [
        "The App file 'kept_table' has no record for the table 'kept_table_product'. "
        "Druks keeps the table with its data."
    ]


async def test_druks_refuses_a_field_whose_type_changed_and_changes_no_table(
    manifests, declared_services, druks_db
):
    await load_records(manifests, druks_db, "changed_type", TRACKED)

    with pytest.raises(TableChangeError) as refused:
        await load_records(
            manifests,
            druks_db,
            "changed_type",
            TRACKED.replace("{name: score, type: number}", "{name: score, type: text}")
            + "      - {name: notes, type: text}\n",
        )

    assert str(refused.value) == (
        "The App file 'changed_type' changes the type of the field 'score' of the record "
        "'Peer'. The table holds NUMERIC, and the file gives VARCHAR. Put the old type "
        "back, or give the field a new name."
    )
    columns = await (await druks_db.connection()).run_sync(read_columns, "changed_type_product")
    assert "notes" not in columns


async def test_druks_refuses_a_field_that_links_another_record_than_before(
    manifests, declared_services, druks_db
):
    await load_records(manifests, druks_db, "changed_link", TRACKED)

    with pytest.raises(TableChangeError) as refused:
        await load_records(
            manifests,
            druks_db,
            "changed_link",
            TRACKED.replace("{name: team, type: Team}", "{name: team, type: Product}"),
        )

    assert str(refused.value) == (
        "The App file 'changed_link' changes the record that the field 'team' of the "
        "record 'Peer' links. The table links the table 'changed_link_team'. Put the old "
        "record back, or give the field a new name."
    )


async def test_choices_and_a_change_between_the_text_types_change_no_table(
    manifests, declared_services, druks_db
):
    await load_records(manifests, druks_db, "text_types", TRACKED)
    await load_records(
        manifests,
        druks_db,
        "text_types",
        TRACKED.replace("{name: website, type: text}", "{name: website, type: markdown}").replace(
            "{name: stage, type: text}", "{name: stage, type: text, choices: [new, known]}"
        ),
    )

    connection = await druks_db.connection()
    changes = await connection.run_sync(list_table_changes, get_app("text_types"))

    assert changes == ([], [], [], [])


async def test_each_row_of_a_record_that_gets_its_first_workflow_takes_the_time_of_the_change(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "first_workflow", TRACKED)
    await add_row(druks_db, records.Peer, {"repo": "getdruks/druks"})
    now = await druks_db.scalar(text("SELECT now()"))

    await load_records(
        manifests,
        druks_db,
        "first_workflow",
        TRACKED
        + "workflows:\n  - name: compare_peer\n    record: Peer\n    steps:\n"
        + '      - {name: compare, run: "true"}\n',
    )

    row = (
        await druks_db.execute(text("SELECT created_at, updated_at FROM first_workflow_peer"))
    ).one()
    assert row == (now, now)


async def test_a_row_added_while_a_record_had_no_workflow_takes_the_time_of_the_change(
    manifests, declared_services, druks_db
):
    with_workflow = TRACKED + (
        "workflows:\n  - name: compare_peer\n    record: Peer\n    steps:\n"
        '      - {name: compare, run: "true"}\n'
    )
    await load_records(manifests, druks_db, "workflow_back", with_workflow)
    records = await load_records(manifests, druks_db, "workflow_back", TRACKED)
    await add_row(druks_db, records.Peer, {"repo": "getdruks/druks"})
    now = await druks_db.scalar(text("SELECT now()"))

    await load_records(manifests, druks_db, "workflow_back", with_workflow)

    row = (
        await druks_db.execute(text("SELECT created_at, updated_at FROM workflow_back_peer"))
    ).one()
    assert row == (now, now)


async def test_a_new_key_field_has_one_unique_rule(manifests, declared_services, druks_db):
    await load_records(manifests, druks_db, "new_key", TRACKED)

    await load_records(
        manifests,
        druks_db,
        "new_key",
        TRACKED.replace("type: repository, key: true", "type: repository").replace(
            "{name: stage, type: text}", "{name: handle, type: slug, key: true}"
        ),
    )

    uniques = await (await druks_db.connection()).run_sync(
        lambda sync: inspect(sync).get_unique_constraints("new_key_peer")
    )
    assert [unique["column_names"] for unique in uniques] == [["handle"]]


async def test_a_table_of_a_turned_off_app_file_belongs_to_no_other_app(
    tmp_path, monkeypatch, manifests, declared_services, druks_db, caplog
):
    vendor = (
        "records:\n  - name: Vendor\n    fields:\n      - {name: name, type: slug, key: true}\n"
    )
    (manifests / "turned_off_more.yaml").write_text(
        APP_FILE.replace("peer_tracker", "turned_off_more") + vendor
    )
    await load_records(manifests, druks_db, "turned_off", TRACKED)
    configuration = tmp_path / "druks.toml"
    configuration.write_text("[apps.turned_off_more]\nenabled = false\n")
    monkeypatch.setenv("DRUKS_CONFIG", str(configuration))
    configure_settings(Settings().model_copy(update={"data_dir": tmp_path}))

    caplog.set_level("INFO", logger="druks.manifests.tables")
    await load_records(manifests, druks_db, "turned_off", TRACKED)

    assert caplog.messages == []


async def test_a_change_that_the_rows_do_not_fit_changes_no_table(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "rows_misfit", TRACKED)
    await add_row(druks_db, records.Peer, {"repo": "getdruks/druks"})

    with pytest.raises(TableChangeError) as refused:
        async with druks_db.begin_nested():
            await load_records(
                manifests,
                druks_db,
                "rows_misfit",
                TRACKED.replace("type: repository, key: true", "type: repository").replace(
                    "{name: stage, type: text}", "{name: stage, type: text, key: true}"
                ),
            )

    assert str(refused.value) == (
        "The rows of the record 'Peer' of the App file 'rows_misfit' do not fit the file: "
        'column "stage" of relation "rows_misfit_peer" contains null values. Change the '
        "rows, or put the file back."
    )
    columns = await (await druks_db.connection()).run_sync(read_columns, "rows_misfit_peer")
    assert (columns["repo"], columns["stage"]) == (("VARCHAR", False), ("VARCHAR", True))


async def test_druks_refuses_a_new_key_of_a_record_that_has_rows(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "new_key", TRACKED)
    await add_row(druks_db, records.Peer, {"repo": "getdruks/druks"})

    with pytest.raises(TableChangeError) as refused:
        await load_records(
            manifests,
            druks_db,
            "new_key",
            TRACKED.replace("type: repository, key: true", "type: repository").replace(
                "{name: stage, type: text}", "{name: handle, type: slug, key: true}"
            ),
        )

    assert str(refused.value) == (
        "The App file 'new_key' adds the key 'handle' to the record 'Peer', and the rows "
        "of the record have no value for it. Add the field without 'key', fill it on each "
        "row, then add 'key'."
    )


async def test_init_db_makes_two_records_that_link_each_other(
    manifests, declared_services, druks_db
):
    await load_records(
        manifests,
        druks_db,
        "linked_records",
        TRACKED.replace(
            "{name: name, type: slug, key: true}\n  - name: Product",
            "{name: name, type: slug, key: true}\n      - {name: lead, type: Peer}\n"
            "  - name: Product",
        ),
    )

    connection = await druks_db.connection()
    team = await connection.run_sync(read_columns, "linked_records_team")
    assert team["lead"] == ("INTEGER", True)


async def test_init_db_reads_no_module_named_manifest_of_a_python_app(
    manifests, declared_services, druks_db, monkeypatch
):
    await load_records(manifests, druks_db, "python_neighbour", TRACKED)
    package = get_app("field_notes").package
    own = ModuleType(f"{package}.manifest")
    own.version = "1"
    monkeypatch.setitem(sys.modules, f"{package}.manifest", own)

    await (await druks_db.connection()).run_sync(change_file_tables)


def test_a_wrong_file_stops_init_db_before_any_table_changes(manifests, monkeypatch):
    (manifests / "peer-tracker.yaml").write_text(APP_FILE + "colour: blue\n")
    migrated = []
    monkeypatch.setattr(cli, "run_migrations", migrated.append)
    monkeypatch.setattr(sys, "argv", ["druks", "init-db"])
    monkeypatch.setenv("DRUKS_DATA_DIR", str(manifests.parent))

    with pytest.raises(ManifestError):
        cli.main()

    assert not migrated


@pytest.mark.skipif(
    not os.environ.get("DRUKS_TEST_APP_FILE"),
    reason="DRUKS_TEST_APP_FILE names no App file to load",
)
async def test_init_db_makes_the_tables_of_the_app_file_that_druks_test_app_file_names(
    manifests, declared_services, druks_db
):
    shutil.copy(os.environ["DRUKS_TEST_APP_FILE"], manifests)
    loader.load_installed_apps()
    connection = await druks_db.connection()

    await connection.run_sync(change_file_tables)

    for app in app_registry.all():
        if app.has_app_file:
            assert await connection.run_sync(list_table_changes, app) == ([], [], [], [])


async def test_web_does_not_start_on_an_app_file_whose_tables_druks_init_db_did_not_make(
    manifests, declared_services, druks_db
):
    await load_records(manifests, druks_db, "no_tables", TRACKED, change_tables=False)

    with pytest.raises(TableMismatchError) as refused:
        await (await druks_db.connection()).run_sync(check_file_tables)

    assert "The tables of the App file 'no_tables' do not match the file." in str(refused.value)
    assert "Run `druks init-db`" in str(refused.value)


async def test_web_starts_after_druks_init_db_made_the_tables(
    manifests, declared_services, druks_db
):
    await load_records(manifests, druks_db, "made_tables", TRACKED)

    await (await druks_db.connection()).run_sync(check_file_tables)


async def test_web_does_not_start_on_a_new_field_and_names_its_column(
    manifests, declared_services, druks_db
):
    await load_records(manifests, druks_db, "new_field", TRACKED)
    await load_records(
        manifests,
        druks_db,
        "new_field",
        TRACKED.replace("{name: stage, type: text}", "{name: notes, type: text}"),
        change_tables=False,
    )

    with pytest.raises(TableMismatchError) as refused:
        await (await druks_db.connection()).run_sync(check_file_tables)

    assert str(refused.value) == (
        "The tables of the App file 'new_field' do not match the file. `druks init-db` "
        "would add the column 'notes' to the table 'new_field_peer'. To start Druks without "
        "the app, set `enabled = false` under `[apps.new_field]` in druks.toml.\n"
        "Run `druks init-db`, then start Druks again."
    )


async def test_web_does_not_start_on_a_key_that_moved_and_names_each_change(
    manifests, declared_services, druks_db
):
    await load_records(manifests, druks_db, "moved_key", TRACKED)
    await load_records(
        manifests,
        druks_db,
        "moved_key",
        TRACKED.replace(
            "{name: repo, type: repository, key: true}", "{name: repo, type: repository}"
        ).replace("{name: website, type: text}", "{name: website, type: text, key: true}"),
        change_tables=False,
    )

    with pytest.raises(TableMismatchError) as refused:
        await (await druks_db.connection()).run_sync(check_file_tables)

    assert str(refused.value) == (
        "The tables of the App file 'moved_key' do not match the file. `druks init-db` would "
        "let the column 'repo' of the table 'moved_key_peer' take an empty value; let the "
        "column 'website' of the table 'moved_key_peer' take no empty value; remove the "
        "unique rule 'moved_key_peer_repo_key' from the table 'moved_key_peer'; add a "
        "unique rule on 'website' to the table 'moved_key_peer'. To start Druks without the "
        "app, set `enabled = false` under `[apps.moved_key]` in druks.toml.\n"
        "Run `druks init-db`, then start Druks again."
    )


async def test_web_does_not_start_on_a_change_that_druks_init_db_refuses(
    manifests, declared_services, druks_db
):
    await load_records(manifests, druks_db, "refused_type", TRACKED)
    await load_records(
        manifests,
        druks_db,
        "refused_type",
        TRACKED.replace("{name: score, type: number}", "{name: score, type: text}"),
        change_tables=False,
    )

    with pytest.raises(TableMismatchError) as refused:
        await (await druks_db.connection()).run_sync(check_file_tables)

    assert str(refused.value) == (
        "The App file 'refused_type' changes the type of the field 'score' of the record "
        "'Peer'. The table holds NUMERIC, and the file gives VARCHAR. Put the old type "
        "back, or give the field a new name. To start Druks without the app, set "
        "`enabled = false` under `[apps.refused_type]` in druks.toml.\n"
        "Run `druks init-db`, then start Druks again."
    )


async def test_web_starts_when_a_field_left_the_file_and_its_column_is_kept(
    manifests, declared_services, druks_db
):
    await load_records(manifests, druks_db, "left_field", TRACKED)
    await load_records(
        manifests,
        druks_db,
        "left_field",
        TRACKED.replace("      - {name: website, type: text}\n", ""),
        change_tables=False,
    )

    await (await druks_db.connection()).run_sync(check_file_tables)


async def test_web_starts_when_druks_toml_turns_off_the_app_whose_tables_do_not_match(
    tmp_path, monkeypatch, manifests, declared_services, druks_db
):
    await load_records(manifests, druks_db, "off_mismatch", TRACKED, change_tables=False)
    configuration = tmp_path / "druks.toml"
    configuration.write_text("[apps.off_mismatch]\nenabled = false\n")
    monkeypatch.setenv("DRUKS_CONFIG", str(configuration))
    configure_settings(Settings().model_copy(update={"data_dir": tmp_path}))
    loader.load_installed_apps()

    await (await druks_db.connection()).run_sync(check_file_tables)


WORK = """
  - name: score_peer
    record: Peer
    steps:
      - name: look
        instruction: scout
  - name: sweep
    steps:
      - name: collect
        run: "true"
instructions:
  - name: scout
    description: Reads the repository of a peer.
    prompt: Read {{ record.repo }}.
    outputs:
      - name: stage
      - name: score
      - name: tags
        optional: true
      - name: active
      - name: due
      - name: features
      - name: rank
        type: number
        minimum: 1
        maximum: 5
      - name: summary
        type: text
        maxLength: 20
      - name: headline
        type: text
        value: "{{ record.repo }}"
"""
ANSWER = {
    "stage": "known",
    "score": 12,
    "tags": None,
    "active": True,
    "due": datetime(2026, 12, 1, 9, 0, tzinfo=UTC),
    "features": [{"title": "Boards"}],
    "rank": 2.5,
    "summary": "Ships fast.",
}


def test_each_instruction_and_each_workflow_of_an_app_file_is_in_the_registry(
    manifests, declared_services
):
    (manifests / "work.yaml").write_text(APP_FILE.replace("peer_tracker", "work") + RECORDS + WORK)

    declare_gmail()

    loader.load_installed_apps()

    scout = get_instruction("work.scout")
    assert (scout.prompt_text, scout.description) == (
        "Read {{ record.repo }}.",
        "Reads the repository of a peer.",
    )
    assert not (scout.include_plugins or scout.include_mcp)
    assert {workflow.kind for workflow in get_app("work").workflows.all()} == {
        "work.compare_peer",
        "work.score_peer",
        "work.sweep",
    }
    peer = sys.modules["druks_manifest_work.manifest"].Peer
    assert get_workflow("work.score_peer").subject is peer
    assert not get_workflow("work.sweep").subject
    assert get_app("work").subjects() == [peer]


WORKFLOW_FILE = """
apiVersion: druks/v1
kind: Workflow
name: osv-scan-dependencies
runs:
  onDemand: true
instructions:
  - name: triage
    prompt: Sort the findings of the scan.
    outputs:
      - name: summary
        type: text
steps:
  - name: triage
    instruction: triage
"""


def test_a_workflow_file_is_a_workflow_of_the_installation(manifests):
    (manifests / "osv-scan-dependencies.yaml").write_text(
        WORKFLOW_FILE.replace("onDemand: true", 'onDemand: true\n  onSchedule: "0 0 1 1 *"')
    )

    loader.load_installed_apps()

    workflow = get_workflow("osv-scan-dependencies")
    triage = get_instruction("osv-scan-dependencies.triage")
    assert not (workflow.app or triage.app)
    assert workflow.every == "0 0 1 1 *"
    assert triage.prompt_text == "Sort the findings of the scan."
    assert workflow in iter_workflows()
    assert triage in iter_instructions()


SERVICE_FILE = """
apiVersion: druks/v1
kind: Service
name: resend
description: Sends the email of an app.
host: api.resend.com
secrets:
  - name: api_key
    label: API key
    help: Create a key at resend.com/api-keys.
"""

STEP_FILE = """
apiVersion: druks/v1
kind: Step
name: resend-send-email
secrets: [resend.api_key]
run: curl https://api.resend.com/emails
"""


def test_a_service_file_is_a_service_with_a_secret_field_on_its_card(manifests, declared_services):
    (manifests / "resend.yaml").write_text(SERVICE_FILE)

    loader.load_installed_apps()

    service = service_registry.get("resend")
    assert (service.host, service.description) == ("api.resend.com", "Sends the email of an app.")
    keys = ("name", "label", "help", "type")
    assert [{key: field[key] for key in keys} for field in service.connect_fields()] == [
        {
            "name": "api_key",
            "label": "API key",
            "help": "Create a key at resend.com/api-keys.",
            "type": "secret",
        }
    ]


def test_a_fact_of_a_service_file_is_a_text_field_on_its_card(manifests, declared_services):
    fact = "facts:\n  - name: domain\n    label: Sending domain\n"
    (manifests / "resend.yaml").write_text(SERVICE_FILE + fact)

    loader.load_installed_apps()

    fields = service_registry.get("resend").connect_fields()
    assert [(field["name"], field["label"], field["type"]) for field in fields] == [
        ("api_key", "API key", "secret"),
        ("domain", "Sending domain", "str"),
    ]


async def test_an_admin_connects_a_service_file_on_its_card(
    manifests, declared_services, druks_client
):
    (manifests / "resend.yaml").write_text(SERVICE_FILE)
    loader.load_installed_apps()

    saved = await druks_client.post("/api/services/resend", json={"api_key": "re_123"})

    assert saved.status_code == 200
    cards = (await druks_client.get("/api/services")).json()
    [card] = [card for card in cards if card["slug"] == "resend"]
    assert card["connected"]


def test_the_check_accepts_the_folder_again_after_the_load(manifests, declared_services):
    (manifests / "resend.yaml").write_text(SERVICE_FILE)
    (manifests / "resend-send-email.yaml").write_text(STEP_FILE)
    loader.load_installed_apps()

    check_manifests([], installation=manifests)


async def test_an_account_on_no_team_can_use_the_workflow_of_a_workflow_file(manifests, druks_db):
    (manifests / "osv-scan-dependencies.yaml").write_text(WORKFLOW_FILE)
    loader.load_installed_apps()
    await Account.get_or_create(druks_db, "admin@example.com")
    outsider = await Account.get_or_create(druks_db, "op@example.com")
    await Team.create(druks_db, name="Notes", member_ids=[], apps=["field_notes"])

    kinds = await outsider.list_workflow_names()

    assert "osv-scan-dependencies" in kinds
    assert not [kind for kind in kinds if kind.startswith("field_notes.")]


async def test_an_account_that_is_no_admin_reads_a_run_of_a_workflow_file(
    manifests, druks_db, tmp_path
):
    (manifests / "osv-scan-dependencies.yaml").write_text(WORKFLOW_FILE)
    loader.load_installed_apps()
    await Account.get_or_create(druks_db, "admin@example.com")
    run = await seed_run(druks_db, kind="osv-scan-dependencies")
    call = await seed_call(druks_db, run, "osv-scan-dependencies.triage")
    await Artifact.record(
        druks_db,
        call_dir=call.call_dir,
        call_id=call.id,
        kind="markdown",
        title="Findings",
        content="No finding.",
        event={},
    )
    artifact = await Artifact.get_for_call(druks_db, call.id)
    started = await seed_run(druks_db, kind="osv-scan-dependencies")
    await druks_db.execute(
        update(workflow_status)
        .where(workflow_status.c.workflow_uuid == started.id)
        .values(attributes={"caused_by": run.id})
    )
    # configure_app_for_test sends each request as op@example.com, who is no admin.
    client = TestClient(configure_app_for_test(settings=make_settings(tmp_path)))

    requests = [
        client.get(f"/api/runs/{run.id}"),
        client.get(f"/api/agent-calls/{call.id}"),
        client.get(f"/api/transcripts/{call.id}/files"),
        client.get(f"/api/artifacts/{artifact.id}"),
    ]

    assert [response.status_code for response in requests] == [200] * 4
    assert requests[0].json()["started"] == [
        {"id": started.id, "label": "Osv scan dependencies", "state": "running"}
    ]
    assert (await get_run_card(run)).title == "Osv scan dependencies"


def test_the_contract_of_an_instruction_refuses_an_answer_that_the_outputs_do_not_allow(
    manifests, declared_services
):
    (manifests / "answers.yaml").write_text(
        APP_FILE.replace("peer_tracker", "answers") + RECORDS + WORK
    )

    declare_gmail()

    loader.load_installed_apps()

    contract = get_instruction("answers.scout").contract
    assert contract.model_validate(ANSWER).model_dump() == ANSWER
    wrong = {
        "stage": "old",
        "score": "high",
        "tags": "one",
        "active": "maybe",
        "due": "soon",
        "features": [{"name": "Boards"}],
        "rank": 9,
        "summary": "long " * 5,
    }
    with pytest.raises(ValidationError) as refused:
        contract.model_validate(wrong | {"headline": "druks"})
    assert {error["loc"][0] for error in refused.value.errors()} == {*wrong, "headline"}
    # The agent reads the limits in the schema, so each one is a word of JSON Schema.
    assert contract.model_json_schema()["properties"]["rank"]["anyOf"] == [
        {"type": "integer", "minimum": 1, "maximum": 5},
        {"type": "number", "minimum": 1, "maximum": 5},
    ]


def test_a_part_of_an_input_is_required_unless_it_says_optional(manifests):
    (manifests / "plans.yaml").write_text(
        APP_FILE.replace("peer_tracker", "plans")
        + textwrap.dedent("""
            workflows:
              - name: plan
                inputs:
                  - name: brief
                    fields:
                      - {name: goal, type: text}
                      - {name: deadline, type: time, optional: true}
                steps:
                  - {name: work, run: "true"}
            """)
    )
    loader.load_installed_apps()
    model = get_workflow("plans.plan")._run_input_model

    model.model_validate({"brief": {"goal": "Ship", "deadline": None}})
    with pytest.raises(ValidationError) as refused:
        model.model_validate({"brief": {"goal": None, "deadline": None}})
    assert [error["loc"] for error in refused.value.errors()] == [("brief", "goal")]


INPUTS = """
workflows:
  - name: plan
    inputs:
      - {name: count, type: number, maximum: 5}
      - {name: score, type: number, minimum: 1.5, maximum: 2.5}
      - {name: code, type: text, maxLength: 5}
      - {name: from, type: text}
      - {name: subject, type: text}
      - {name: depth, type: number, optional: true, default: 3}
      - name: brief
        fields:
          - {name: model_config, type: text}
    steps:
      - {name: work, run: "true"}
"""


def test_druks_loads_an_app_file_with_each_shape_of_the_format(manifests, declared_services):
    shutil.copy(Path(__file__).parent / "vendor-review.yaml", manifests)
    shutil.copy(Path(__file__).parent / "resend.yaml", manifests)

    loader.load_installed_apps()

    contract = get_instruction("vendor_review.settings").contract
    answer = {"verdicts": [{"plan_code": "team", "fit": "good", "note": None}], "copy": "# Fit"}
    assert contract.model_validate(answer).model_dump(mode="json") == answer
    assert callable(get_app("vendor_review").settings)


PYTHON_APP_FILE = """
apiVersion: druks/v1
kind: App
name: vendor_review
records:
  - name: Plan
    fields:
      - {name: code, type: slug, key: true}
"""


@pytest.fixture
def python_app(manifests):
    """An App file with the package vendor_review_code beside the tests."""
    (manifests / "vendor-review.yaml").write_text(PYTHON_APP_FILE + "python: vendor_review_code\n")
    yield
    for name in [name for name in sys.modules if name.startswith("vendor_review_code")]:
        del sys.modules[name]


async def test_a_page_of_the_python_package_reads_a_record_of_the_app_file(python_app):
    loader.load_installed_apps()

    [page] = get_app("vendor_review").pages()

    assert (await page.function()).description == "Each row of vendor_review_plan."


async def test_the_page_of_the_python_package_at_its_root_is_the_home_page_of_the_app(
    python_app,
):
    loader.load_installed_apps()

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/vendor_review/pages")).json()

    assert page["description"] == "Each row of vendor_review_plan."


def test_a_workflow_of_the_python_package_belongs_to_the_app_of_the_file(python_app):
    loader.load_installed_apps()

    get_app("vendor_review").discover()

    assert get_workflow("vendor_review.compare").app == "vendor_review"


def test_two_app_files_cannot_name_one_python_package(manifests, python_app):
    (manifests / "peer-tracker.yaml").write_text(APP_FILE + "python: vendor_review_code\n")

    with pytest.raises(ValueError, match="'vendor_review_code' already belongs to 'peer_tracker'"):
        loader.load_installed_apps()


@pytest.mark.parametrize(
    ("python", "part", "refusal"),
    [
        (
            "absent_code",
            None,
            "'absent_code' names no installed package. Install the package, or remove 'python'.",
        ),
        (
            "broken_code",
            "services.py",
            "The package 'broken_code' has a 'services' module. Each service is its own "
            "package or a Service file. Move the service out of the package.",
        ),
        (
            "broken_code",
            "models.py",
            "The package 'broken_code' has a 'models' module. The App file makes the tables "
            "of the app. Make each table a record of the file.",
        ),
        (
            "broken_code",
            "manifest.py",
            "The package 'broken_code' has a 'manifest' module. Druks makes "
            "'broken_code.manifest' with the classes of the file. Give the module another name.",
        ),
        (
            "broken_code",
            "migrations",
            "The package 'broken_code' has a 'migrations' folder. The App file makes the "
            "tables of the app. Remove the folder.",
        ),
        (
            "broken_code.reports",
            None,
            "'broken_code.reports' is not the name of a top-level package. Name one "
            "installed package with no dot, such as acme_reports.",
        ),
    ],
)
def test_the_check_refuses_a_python_package_that_an_app_file_cannot_use(
    manifests, tmp_path, monkeypatch, python, part, refusal
):
    package = tmp_path / "packages" / "broken_code"
    package.mkdir(parents=True)
    # The check runs no code of the package.
    (package / "__init__.py").write_text("raise RuntimeError('The check imported the app.')\n")
    if part == "migrations":
        (package / part).mkdir()
    elif part:
        (package / part).touch()
    monkeypatch.syspath_prepend(tmp_path / "packages")
    path = manifests / "vendor-review.yaml"
    path.write_text(PYTHON_APP_FILE + f"python: {python}\n")

    with pytest.raises(ManifestError) as refused:
        loader.load_installed_apps()

    assert str(refused.value) == f"{path}: python: {refusal}"


def test_the_input_of_a_workflow_keeps_its_limits_and_any_name_and_fills_no_default(manifests):
    (manifests / "inputs.yaml").write_text(APP_FILE.replace("peer_tracker", "inputs") + INPUTS)
    loader.load_installed_apps()
    model = get_workflow("inputs.plan")._run_input_model
    given = {
        "count": 5,
        "score": 2,
        "code": "short",
        "from": "Ana",
        "subject": "Plans",
        "brief": {"model_config": "x"},
    }

    assert model.model_validate(given).model_dump(mode="json") == given | {"depth": None}
    assert model.model_validate(given | {"score": 1.75}).model_dump()["score"] == 1.75
    with pytest.raises(ValidationError) as refused:
        model.model_validate(given | {"count": 10, "score": 1, "code": "too long"})
    assert {error["loc"][0] for error in refused.value.errors()} == {"count", "score", "code"}
    with pytest.raises(ValidationError):
        model.model_validate(given | {"score": 3})


NAMES = """
instructions:
  - name: discover
    prompt: Look.
    outputs:
      - {name: copy, type: text}
workflows:
  - name: plan
    steps:
      - {name: look, instruction: discover}
"""


def test_an_instruction_and_an_output_take_the_name_of_an_attribute_of_python(manifests):
    (manifests / "names.yaml").write_text(APP_FILE.replace("peer_tracker", "names") + NAMES)
    loader.load_installed_apps()
    answer = {"copy": "Ships fast."}

    contract = get_instruction("names.discover").contract
    assert contract.model_validate(answer).model_dump(mode="json") == answer
    assert callable(get_app("names").discover)


def test_a_text_output_with_no_max_length_takes_the_length_of_its_type(manifests):
    (manifests / "lengths.yaml").write_text(
        APP_FILE.replace("peer_tracker", "lengths")
        + textwrap.dedent("""
            instructions:
              - name: write
                prompt: Write.
                outputs:
                  - {name: note, type: text}
                  - {name: report, type: markdown}
                  - {name: repo, type: repository}
                  - {name: title, type: text, maxLength: 20}
            """)
    )
    loader.load_installed_apps()
    properties = get_instruction("lengths.write").contract.model_json_schema()["properties"]

    assert {name: value["maxLength"] for name, value in properties.items()} == {
        "note": 2000,
        "report": 64000,
        "repo": 140,
        "title": 20,
    }


def test_an_instruction_with_skills_and_no_prompt_follows_its_skills(manifests):
    (manifests / "skills.yaml").write_text(
        APP_FILE.replace("peer_tracker", "skills")
        + textwrap.dedent("""
            instructions:
              - name: price
                skills: [pricing-research, tables]
                outputs:
                  - {name: summary, type: text}
            """)
    )
    loader.load_installed_apps()

    assert get_instruction("skills.price").prompt_text == (
        "Follow the skills pricing-research, tables. Give the answer that the schema asks for."
    )


def test_an_output_with_rows_of_its_own_fields_is_in_the_contract(manifests):
    (manifests / "rows.yaml").write_text(
        APP_FILE.replace("peer_tracker", "rows")
        + textwrap.dedent("""
            instructions:
              - name: judge
                prompt: Judge.
                outputs:
                  - name: verdicts
                    many: true
                    fields:
                      - {name: feature, type: slug}
                      - {name: note, type: text, optional: true}
            """)
    )
    loader.load_installed_apps()
    contract = get_instruction("rows.judge").contract

    answer = {"verdicts": [{"feature": "boards", "note": None}]}
    assert contract.model_validate(answer).model_dump(mode="json") == answer
    with pytest.raises(ValidationError):
        contract.model_validate({"verdicts": [{"feature": None, "note": None}]})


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


SHELVES = """
records:
  - name: Shelf
    fields:
      - {name: code, type: slug, key: true}
      - {name: books, type: Book, many: true}
      - {name: label, type: text}
  - name: Book
    fields:
      - {name: title, type: text, key: true}
      - {name: stage, choices: [new, read], editable: true}
      - {name: due, type: time}
      - {name: shelf, type: Shelf, editable: true}
  - name: Loan
    fields:
      - {name: reader, type: slug, key: true}
      - {name: book, type: Book}
workflows:
  - name: read_book
    record: Book
    runs:
      onRecordAdd: true
      onDemand: true
    needs: [shelf.label]
    inputs:
      - {name: stage, type: text, optional: true, default: new}
      - {name: due, optional: true, default: "2026-12-02T10:00:00+00:00"}
      - {name: shelf, optional: true}
    steps:
      - {name: read, run: "true"}
  - name: sort_shelf
    record: Shelf
    runs:
      onDemand: true
    needs: [books]
    steps:
      - {name: sort, run: "true"}
  - name: count_shelves
    runs:
      onDemand: true
    needs: [floor]
    inputs:
      - {name: floor, type: text, optional: true}
    steps:
      - {name: count, run: "true"}
"""


def mount_app_files(account=None) -> FastAPI:
    """The web app with each loaded app, called by ``account``, or else by an admin."""
    api = FastAPI()
    loader.load(api)
    api.dependency_overrides[current_account] = lambda: account or Account(role=Role.ADMIN)
    return api


async def test_an_add_makes_one_row_and_a_second_add_of_its_key_is_refused(
    manifests, druks_db, declared_services
):
    # Each test takes an app name of its own, because Python keeps a class after the test.
    vendors = (Path(__file__).parent / "vendor-review.yaml").read_text()
    (manifests / "vendor-adds.yaml").write_text(vendors.replace("vendor_review", "vendor_adds"))
    shutil.copy(Path(__file__).parent / "resend.yaml", manifests)
    loader.load_installed_apps()
    connection = await druks_db.connection()
    await connection.run_sync(change_file_tables)
    vendor = {"repo": "getdruks/druks", "subject": "tools"}

    async with asgi_client(mount_app_files()) as client:
        added = await client.post("/api/vendor_adds/actions/records/vendor/add", json=vendor)
        again = await client.post("/api/vendor_adds/actions/records/vendor/add", json=vendor)

    table = sys.modules["druks_manifest_vendor_adds.manifest"].Vendor.__table__
    rows = (await druks_db.execute(select(table.c.id, table.c.repo))).all()
    assert added.status_code == 201
    assert rows == [(added.json()["id"], "getdruks/druks")]
    assert added.json()["key"] == "getdruks/druks"
    assert again.status_code == 409
    assert again.json()["detail"] == (
        "A Vendor with the key 'getdruks/druks' exists. Give another key."
    )


async def test_an_add_refuses_a_value_outside_the_choices_and_makes_no_row(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "add_choices", SHELVES)

    async with asgi_client(mount_app_files()) as client:
        refused = await client.post(
            "/api/add_choices/actions/records/book/add", json={"title": "Dune", "stage": "lost"}
        )

    assert refused.status_code == 422
    assert refused.json()["detail"][0]["loc"] == ["body", "stage"]
    assert not (await druks_db.scalars(select(records.Book.__table__.c.title))).all()


async def test_a_row_added_with_a_link_joins_the_list_of_the_linked_row(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "add_links", SHELVES)

    async with asgi_client(mount_app_files()) as client:
        shelf = await client.post("/api/add_links/actions/records/shelf/add", json={"code": "a1"})
        await client.post(
            "/api/add_links/actions/records/book/add", json={"title": "Dune", "shelf": "a1"}
        )

    table = records.Book.__table__
    book = (await druks_db.execute(select(table.c.shelf, table.c["_shelf_id"]))).one()
    assert tuple(book) == (shelf.json()["id"], shelf.json()["id"])


async def test_an_add_refuses_a_link_whose_key_names_no_row(manifests, declared_services, druks_db):
    await load_records(manifests, druks_db, "add_unknown_link", SHELVES)

    async with asgi_client(mount_app_files()) as client:
        refused = await client.post(
            "/api/add_unknown_link/actions/records/book/add",
            json={"title": "Dune", "shelf": "b2"},
        )
        empty = await client.post(
            "/api/add_unknown_link/actions/records/book/add", json={"title": "Dune", "shelf": ""}
        )

    assert refused.status_code == 422
    assert refused.json()["detail"] == (
        "'shelf' gives the key 'b2', and it names no row of 'Shelf'. Give the key of one row."
    )
    # The shelf is an input that is not required, so an empty text is no shelf.
    assert empty.status_code == 201


# Pydantic warns when it writes a default that it did not convert.
@pytest.mark.filterwarnings("error::UserWarning")
async def test_a_field_that_the_add_leaves_out_takes_the_default_of_its_input(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "add_default", SHELVES)

    async with asgi_client(mount_app_files()) as client:
        await client.post("/api/add_default/actions/records/book/add", json={"title": "Dune"})

    table = records.Book.__table__
    book = (await druks_db.execute(select(table.c.stage, table.c.due))).one()
    assert tuple(book) == ("new", datetime(2026, 12, 2, 10, tzinfo=UTC))


MAILBOXES = """
records:
  - name: Mailbox
    fields:
      - {name: account, type: gmail, key: true}
      - {name: label, type: text, editable: true}
workflows:
  - name: sort_mail
    record: Mailbox
    runs:
      onDemand: true
    steps:
      - {name: sort, run: "true"}
"""


async def sign_in_to_gmail(session, account, email, *, sub="1"):
    """Connect ``account`` to Gmail as ``email``, and give the id of the sign-in."""
    connection = await VaultSecret.connect(
        session,
        Audience.service("gmail"),
        account_id=account.id,
        refresh_token="refresh-token",
        scopes=[],
        identity={"sub": sub, "email": email},
    )
    return connection.id


async def load_mailboxes(manifests, session, name):
    """Load the App file ``name`` with ``MAILBOXES``, and give two accounts: Ana, signed
    in to Gmail as ana@example.com, and Bo, signed in as bo@example.com."""
    await load_records(manifests, session, name, MAILBOXES)
    ana = await Account.get_or_create(session, "ana@example.com")
    bo = await Account.get_or_create(session, "bo@example.com")
    await sign_in_to_gmail(session, ana, "Ana@Example.com")
    await sign_in_to_gmail(session, bo, "bo@example.com", sub="2")
    return ana, bo


@contextlib.asynccontextmanager
async def call_as(account):
    """A client of the web app that ``account`` calls, as the request of a person sets it."""
    token = current_account_id.set(account.id)
    try:
        async with asgi_client(mount_app_files(account)) as client:
            yield client
    finally:
        current_account_id.reset(token)


async def test_a_record_whose_key_is_a_sign_in_has_each_action_and_asks_for_its_scopes(
    manifests, declared_services, druks_db
):
    await load_records(manifests, druks_db, "mail_actions", MAILBOXES)

    assert list(get_app("mail_actions").operations()) == [
        "add_mailbox",
        "edit_mailbox",
        "list_mailbox",
        "remove_mailbox",
        "repeat_sort_mail",
        "start_sort_mail",
        "stop_schedule",
        "pause_schedule",
    ]
    assert "https://www.googleapis.com/auth/gmail.modify" in service_registry.get("gmail").scopes()


async def test_an_add_keeps_the_sign_in_of_the_caller_and_shows_its_email(
    manifests, declared_services, druks_db
):
    ana, _ = await load_mailboxes(manifests, druks_db, "mail_adds")

    async with call_as(ana) as client:
        added = await client.post(
            "/api/mail_adds/actions/records/mailbox/add", json={"account": "ana@EXAMPLE.com"}
        )
        again = await client.post(
            "/api/mail_adds/actions/records/mailbox/add", json={"account": "ana@example.com"}
        )
        others = await client.post(
            "/api/mail_adds/actions/records/mailbox/add", json={"account": "bo@example.com"}
        )

    table = sys.modules["druks_manifest_mail_adds.manifest"].Mailbox.__table__
    kept = await druks_db.scalar(select(table.c.account))
    assert (added.status_code, added.json()["key"]) == (201, "Ana@Example.com")
    assert kept == (
        await druks_db.scalar(select(VaultSecret.id).where(VaultSecret.account_id == ana.id))
    )
    assert again.json()["detail"] == (
        "A Mailbox with the key 'ana@example.com' exists. Give another key."
    )
    assert (others.status_code, others.json()["detail"]) == (
        422,
        "You have no sign-in to gmail as 'bo@example.com'. Connect it in Settings, or give "
        "one of your sign-ins: Ana@Example.com.",
    )


async def test_only_the_person_who_signed_in_sees_and_changes_a_row_with_a_sign_in(
    manifests, declared_services, druks_db
):
    ana, bo = await load_mailboxes(manifests, druks_db, "mail_owners")
    async with call_as(ana) as client:
        added = await client.post(
            "/api/mail_owners/actions/records/mailbox/add", json={"account": "ana@example.com"}
        )
    row_id = added.json()["id"]
    await druks_db.execute(update(VaultSecret).values(revoked_at=datetime.now(UTC)))

    async with call_as(bo) as client:
        board = await client.get("/api/mail_owners/mailbox")
        edit = await client.post(
            f"/api/mail_owners/actions/records/mailbox/{row_id}/edit", json={"label": "x"}
        )
        start = await client.post(
            f"/api/mail_owners/actions/records/mailbox/{row_id}/workflows/sort_mail/start"
        )
        remove = await client.delete(f"/api/mail_owners/actions/records/mailbox/{row_id}")
    async with call_as(ana) as client:
        own_board = await client.get("/api/mail_owners/mailbox")
        own_edit = await client.post(
            f"/api/mail_owners/actions/records/mailbox/{row_id}/edit", json={"label": "work"}
        )

    refused = f"Druks has no Mailbox with the id {row_id}. Give the id of a row."
    assert board.json()["rows"] == []
    assert [each.json()["detail"] for each in (edit, start, remove)] == [refused] * 3
    assert [row["summary"]["key"] for row in own_board.json()["rows"]] == ["Ana@Example.com"]
    assert own_edit.status_code == 200


async def test_a_start_keeps_the_sign_in_of_the_caller_that_an_input_names(
    manifests, declared_services, druks_db, monkeypatch
):
    ana, _ = await load_mailboxes(manifests, druks_db, "mail_starts")
    notify = """
  - name: notify
    runs:
      onDemand: true
    inputs:
      - {name: sender, type: gmail}
    steps:
      - {name: send, run: "true"}
"""
    await load_records(manifests, druks_db, "mail_starts", MAILBOXES + notify)
    started = []

    async def start(inputs, subject=None):
        started.append(inputs)
        return "run-1"

    monkeypatch.setattr(get_workflow("mail_starts.notify"), "start", start)
    path = "/api/mail_starts/actions/workflows/notify/start"

    async with call_as(ana) as client:
        kept = await client.post(path, json={"sender": "ana@example.com"})
        refused = await client.post(path, json={"sender": "bo@example.com"})

    sign_in = await druks_db.scalar(select(VaultSecret.id).where(VaultSecret.account_id == ana.id))
    assert kept.status_code == 202
    assert started == [{"sender": sign_in}]
    assert refused.status_code == 422


async def test_the_table_of_a_record_whose_key_is_a_sign_in_matches_its_file_after_init_db(
    manifests, declared_services, druks_db
):
    await load_records(manifests, druks_db, "mail_tables", MAILBOXES)
    connection = await druks_db.connection()

    await connection.run_sync(check_file_tables)


async def test_a_row_with_a_sign_in_goes_when_its_sign_in_goes(
    manifests, declared_services, druks_db
):
    ana, _ = await load_mailboxes(manifests, druks_db, "mail_deletes")
    async with call_as(ana) as client:
        await client.post(
            "/api/mail_deletes/actions/records/mailbox/add", json={"account": "ana@example.com"}
        )

    await druks_db.execute(delete(VaultSecret).where(VaultSecret.account_id == ana.id))

    table = sys.modules["druks_manifest_mail_deletes.manifest"].Mailbox.__table__
    assert await druks_db.scalar(select(func.count()).select_from(table)) == 0


async def add_mailbox(manifests, session, name):
    """Load ``MAILBOXES`` as the App file ``name``, add Ana's mailbox, and give Ana, Bo and
    the row."""
    ana, bo = await load_mailboxes(manifests, session, name)
    async with call_as(ana) as client:
        added = await client.post(
            f"/api/{name}/actions/records/mailbox/add", json={"account": "ana@example.com"}
        )
    model = sys.modules[f"druks_manifest_{name}.manifest"].Mailbox
    return ana, bo, await session.get(model, added.json()["id"])


async def test_only_the_owner_reads_the_page_of_a_row_with_a_sign_in(
    manifests, declared_services, druks_db
):
    ana, bo, row = await add_mailbox(manifests, druks_db, "mail_pages")

    async with call_as(ana) as client:
        own = await client.get(f"/api/mail_pages/mailbox/{row.id}")
    async with call_as(bo) as client:
        page = await client.get(f"/api/mail_pages/mailbox/{row.id}")

    assert own.json()["summary"]["key"] == "Ana@Example.com"
    assert (page.status_code, page.json()["detail"]) == (
        404,
        f"Druks has no mailbox '{row.id}'. Open a mailbox that the board lists.",
    )


HOME_RECORDS = (
    RECORDS.replace("name: due", "name: compared_at")
    + """
  - name: watch_product
    record: Product
    steps:
      - {name: watch, run: "true"}
"""
)


def read_table(page, record):
    """The headers of the table of ``record`` on ``page``, and each row as its cells. A
    cell is its text, number or time, and a cell that links a row is that text with the
    subject type and the id of the row."""
    table = next(section for section in page["blocks"] if section["name"] == record)["blocks"][0]
    rows = []
    for row in table["rows"]:
        cells = []
        for cell in row["cells"]:
            shown = cell.get("text", cell.get("number", cell.get("when", cell["value"])))
            if cell.get("link"):
                subject = cell["link"]["subject"]
                shown = (shown, subject["subjectType"], subject["subjectId"])
            cells.append(shown)
        rows.append(cells)
    return [column["label"] for column in table["columns"]], rows


async def test_the_home_page_of_an_app_file_lists_each_field_of_a_row_in_its_cell(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "home_cells", HOME_RECORDS)
    product = await add_row(druks_db, records.Product, {"name": "druks"})
    peer = await add_row(
        druks_db,
        records.Peer,
        {
            "repo": "getdruks/druks",
            "title": "Druks",
            "handle": "druks",
            "stage": "new",
            "score": 12,
            "active": False,
            "compared_at": datetime(2026, 12, 7, tzinfo=UTC),
            "product": product,
            "tags": ["fast", "small"],
        },
    )
    await add_row(druks_db, records.Feature, {"title": "Pages", "_peer_id": peer})
    await add_row(druks_db, records.Feature, {"title": "Runs", "_peer_id": peer})
    empty = await add_row(druks_db, records.Peer, {"repo": "getdruks/empty"})

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/home_cells/pages")).json()

    headers, rows = read_table(page, "peer")
    assert headers == [
        "Repo",
        "Title",
        "Handle",
        "Stage",
        "Score",
        "Active",
        "Compared at",
        "Product",
        "Tags",
        "Features",
        "Status",
    ]
    assert rows == [
        [("getdruks/empty", "peer", str(empty)), *[""] * 8, 0, "subject_status"],
        [
            ("getdruks/druks", "peer", str(peer)),
            "Druks",
            "druks",
            "new",
            12,
            "No",
            "2026-12-07T00:00:00Z",
            ("druks", "product", str(product)),
            "fast, small",
            2,
            "subject_status",
        ],
    ]
    assert read_table(page, "product") == (
        ["Name", "Features", "Status"],
        [[("druks", "product", str(product)), 0, "subject_status"]],
    )


async def test_the_columns_of_a_record_give_the_columns_of_its_list_in_their_order(
    manifests, declared_services, druks_db
):
    records = await load_records(
        manifests,
        druks_db,
        "home_columns",
        HOME_RECORDS.replace(
            "  - name: Peer\n", "  - name: Peer\n    columns: [score, status, repo]\n"
        ),
    )
    peer = await add_row(druks_db, records.Peer, {"repo": "getdruks/druks", "score": 1.5})

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/home_columns/pages")).json()

    assert read_table(page, "peer") == (
        ["Score", "Status", "Repo"],
        [[1.5, "subject_status", ("getdruks/druks", "peer", str(peer))]],
    )


async def test_a_row_with_no_key_shows_its_record_and_id_and_links_to_its_page(
    manifests, declared_services, druks_db
):
    records = await load_records(
        manifests,
        druks_db,
        "home_memos",
        """
records:
  - name: Memo
    columns: [body]
    fields:
      - {name: body, type: text}
workflows:
  - name: tidy
    record: Memo
    steps:
      - {name: tidy, run: "true"}
""",
    )
    memo = await add_row(druks_db, records.Memo, {"body": "Ship it"})

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/home_memos/pages")).json()

    assert read_table(page, "memo") == (
        ["Memo", "Body"],
        [[(f"memo {memo}", "memo", str(memo)), "Ship it"]],
    )


ADD_FORM = RECORDS.replace(
    "      - name: score\n        type: number\n",
    "      - name: score\n        type: number\n        minimum: 0\n        maximum: 10\n",
).replace(
    """  - name: compare_peer
    record: Peer
""",
    """  - name: compare_peer
    record: Peer
    runs:
      onRecordAdd: true
    inputs:
      - {name: title, optional: true, help: The name that people know.}
      - {name: profile, optional: true}
      - {name: handle, optional: true}
      - {name: stage, optional: true, default: known}
      - {name: score, optional: true}
      - {name: active, optional: true}
      - {name: due, optional: true, default: "2026-12-07T09:30:00"}
      - {name: product, optional: true}
      - {name: tags, optional: true}
      - {name: features, optional: true}
      - {name: sizes, type: number, many: true, optional: true}
      - {name: note, type: text, label: Note to the agent}
""",
)


def read_form(page, record):
    """The form under the list of ``record`` on ``page``, or None."""
    blocks = next(section for section in page["blocks"] if section["name"] == record)["blocks"]
    return next((block for block in blocks if block["block"] == "form"), None)


async def test_the_add_form_of_a_record_gives_each_value_of_its_add_the_field_of_its_type(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "add_form", ADD_FORM)
    await add_row(druks_db, records.Product, {"name": "druks"})

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/add_form/pages")).json()

    form = read_form(page, "peer")
    fields = {field["name"]: field for field in form["fields"]}
    assert (form["title"], form["action"]["operation"]) == ("Add Peer", "add_peer")
    # The list of features holds rows, and an add makes one row.
    assert [(field["field"], field["name"]) for field in form["fields"]] == [
        ("text", "repo"),
        ("text", "title"),
        ("text_area", "profile"),
        ("text", "handle"),
        ("select", "stage"),
        ("number", "score"),
        ("checkbox", "active"),
        ("date_time", "due"),
        ("select", "product"),
        ("text_area", "tags"),
        ("text_area", "sizes"),
        ("text", "note"),
    ]
    assert (fields["repo"]["placeholder"], fields["repo"]["isRequired"]) == ("owner/name", True)
    assert (fields["title"]["label"], fields["title"]["helpText"]) == (
        "Title",
        "The name that people know.",
    )
    assert (fields["title"]["isRequired"], fields["profile"]["isMarkdown"]) == (False, True)
    assert (
        [option["value"] for option in fields["stage"]["options"]],
        fields["stage"]["value"],
    ) == (
        ["new", "known"],
        "known",
    )
    assert (fields["score"]["minimum"], fields["score"]["maximum"]) == (0, 10)
    assert fields["due"]["value"] == "2026-12-07T09:30:00Z"
    assert [option["value"] for option in fields["product"]["options"]] == ["druks"]
    assert (fields["tags"]["isList"], fields["sizes"]["isList"]) == (True, True)
    assert (fields["note"]["label"], fields["note"]["isRequired"]) == ("Note to the agent", True)


async def test_a_row_sent_as_the_add_form_sends_it_shows_in_the_list(
    manifests, declared_services, druks_db, github
):
    records = await load_records(manifests, druks_db, "add_form_post", ADD_FORM)
    await add_row(druks_db, records.Product, {"name": "druks"})
    # The shell sends an empty text for each text field left empty, a time in UTC, and a
    # list field as its lines, numbers too.
    sent = {
        "repo": "acme/site",
        "title": "",
        "profile": "",
        "handle": "",
        "stage": "",
        "score": None,
        "active": True,
        "due": "2026-12-07T04:00:00.000Z",
        "product": "druks",
        "tags": ["fast", "small"],
        "sizes": ["3", "4"],
        "note": "Look at the docs.",
    }

    async with asgi_client(mount_app_files()) as client:
        added = await client.post("/api/add_form_post/actions/records/peer/add", json=sent)
        page = (await client.get("/api/add_form_post/pages")).json()

    _, [row] = read_table(page, "peer")
    assert added.status_code == 201
    assert row[:9] == [
        ("acme/site", "peer", str(added.json()["id"])),
        "",
        "",
        "",
        "",
        "Yes",
        "2026-12-07T04:00:00Z",
        "druks",
        "fast, small",
    ]


NO_FORMS = """
records:
  - name: Ping
    fields:
      - {name: host, type: slug, key: true}
    saves:
      onEvent:
        pinger.pinged: {}
  - name: Inbox
    fields:
      - {name: account, type: gmail, key: true}
  - name: Note
    fields:
      - {name: title, type: slug, key: true}
  - name: Brief
    fields:
      - {name: topic, type: slug, key: true}
workflows:
  - name: answer_ping
    record: Ping
    steps:
      - {name: answer, run: "true"}
  - name: sort_inbox
    record: Inbox
    steps:
      - {name: sort, run: "true"}
  - name: file_note
    record: Note
    runs:
      onRecordAdd: true
    inputs:
      - {name: mailbox, type: gmail}
    steps:
      - {name: file, run: "true"}
  - name: write_brief
    record: Brief
    runs:
      onRecordAdd: true
    inputs:
      - name: sources
        fields:
          - {name: url, type: text}
    steps:
      - {name: write, run: "true"}
"""


async def test_a_record_whose_add_the_form_cannot_give_whole_has_no_add_form(
    manifests, declared_services, druks_db, pinger
):
    nested = NO_FORMS.replace(
        "          - {name: url, type: text}",
        "          - name: links\n            fields:\n              - {name: url, type: text}",
    )
    await load_records(manifests, druks_db, "no_forms", nested)

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/no_forms/pages")).json()

    assert [read_form(page, record) for record in ["ping", "brief"]] == [None] * 2


def read_links(page, record):
    """The words and the address of each link under the list of ``record`` on ``page``."""
    blocks = next(section for section in page["blocks"] if section["name"] == record)["blocks"]
    return [(block["label"], block["url"]) for block in blocks if block["block"] == "link"]


async def test_the_add_form_of_a_record_whose_key_is_a_sign_in_lists_the_sign_ins_of_the_caller(
    manifests, declared_services, druks_db
):
    ana, bo = await load_mailboxes(manifests, druks_db, "mail_form")
    second = await VaultSecret.connect(
        druks_db,
        Audience.service("gmail"),
        account_id=ana.id,
        refresh_token="refresh-token",
        scopes=[],
        identity={"sub": "3", "login": "ana-g", "email": "ana.g@example.com"},
    )
    # A sign-in with no name is no option: an add cannot name it.
    await VaultSecret.connect(
        druks_db,
        Audience.service("gmail"),
        account_id=ana.id,
        refresh_token="refresh-token",
        scopes=[],
        identity={"sub": "4"},
    )
    cy = await Account.get_or_create(druks_db, "cy@example.com")

    pages = []
    for account in [ana, bo, cy]:
        async with call_as(account) as client:
            pages.append((await client.get("/api/mail_form/pages")).json())
    async with call_as(ana) as client:
        added = await client.post(
            "/api/mail_form/actions/records/mailbox/add", json={"account": "ana-g"}
        )

    [own, other, none] = [read_form(page, "mailbox")["fields"][0] for page in pages]
    assert (own["field"], own["isRequired"]) == ("select", True)
    assert [(option["label"], option["value"]) for option in own["options"]] == [
        ("Ana@Example.com", "Ana@Example.com"),
        ("ana-g", "ana-g"),
    ]
    assert [option["value"] for option in other["options"]] == ["bo@example.com"]
    assert (none["options"], none["helpText"]) == (
        [],
        "You have no sign-in to Gmail yet. Connect one below.",
    )
    assert read_links(pages[2], "mailbox") == [
        ("Connect a Gmail sign-in", "/api/oauth/gmail/connect?next=/mail_form")
    ]
    table = sys.modules["druks_manifest_mail_form.manifest"].Mailbox.__table__
    assert added.status_code == 201
    assert await druks_db.scalar(select(table.c.account)) == second.id


INPUT_SIGN_IN = """
records:
  - name: Memo
    fields:
      - {name: title, type: slug, key: true}
workflows:
  - name: file_memo
    record: Memo
    runs:
      onRecordAdd: true
    inputs:
      - {name: mailbox, type: gmail, optional: true}
    steps:
      - {name: file, run: "true"}
"""


async def test_an_input_typed_with_a_service_asks_its_scopes_and_takes_a_select_of_sign_ins(
    manifests, declared_services, druks_db
):
    await load_records(manifests, druks_db, "input_sign_in", INPUT_SIGN_IN)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    await sign_in_to_gmail(druks_db, ana, "ana@example.com")

    async with call_as(ana) as client:
        page = (await client.get("/api/input_sign_in/pages")).json()

    assert get_app("input_sign_in").gmail.scopes == (
        "https://www.googleapis.com/auth/gmail.modify",
    )
    mailbox = read_form(page, "memo")["fields"][1]
    assert (mailbox["name"], mailbox["isRequired"]) == ("mailbox", False)
    assert [option["value"] for option in mailbox["options"]] == ["ana@example.com"]
    assert read_links(page, "memo") == [
        ("Connect a Gmail sign-in", "/api/oauth/gmail/connect?next=/input_sign_in")
    ]


async def test_the_home_page_lists_a_row_with_a_sign_in_only_for_its_owner(
    manifests, declared_services, druks_db
):
    ana, bo, row = await add_mailbox(manifests, druks_db, "mail_home")

    async with call_as(ana) as client:
        own = (await client.get("/api/mail_home/pages")).json()
    async with call_as(bo) as client:
        other = (await client.get("/api/mail_home/pages")).json()

    assert read_table(own, "mailbox") == (
        ["Account", "Label", "Status"],
        [[("Ana@Example.com", "mailbox", str(row.id)), "", "subject_status"]],
    )
    assert read_table(other, "mailbox") == (["Account", "Label", "Status"], [])
    [section] = other["blocks"]
    assert (section["title"], section["blocks"][0]["empty"]["title"]) == (
        "Mailbox",
        "No Mailbox yet.",
    )


async def test_only_the_owner_reads_and_acts_on_a_run_on_a_row_with_a_sign_in(
    manifests, declared_services, druks_db
):
    ana, bo, row = await add_mailbox(manifests, druks_db, "mail_runs")
    run = await seed_run(druks_db, kind="mail_runs.sort_mail", subject=row, account_id=ana.id)
    call = await seed_call(druks_db, run, "sort")
    artifact = Artifact(agent_call_id=call.id, kind="markdown", title="Plan", path="plan.md")
    druks_db.add(artifact)
    notification = await Notification.create(
        druks_db, account_id=bo.id, reason="asked", body="b", run_id=run.id
    )
    await druks_db.flush()
    reads = [
        ("get", f"/api/runs/{run.id}"),
        ("post", f"/api/runs/{run.id}/resume"),
        ("post", f"/api/runs/{run.id}/cancel"),
        ("post", f"/api/runs/{run.id}/retry"),
        ("get", f"/api/runs/{run.id}/secrets"),
        ("get", f"/api/gates/{run.id}"),
        ("post", f"/api/gates/{run.id}/answer"),
        ("get", f"/api/agent-calls/{call.id}"),
        ("get", f"/api/artifacts/{artifact.id}"),
        ("get", f"/api/notifications/{notification.id}"),
    ]

    async def read(account, requests):
        """What ``account`` gets for each request: its status, or "hidden" when Druks
        answers as for an object that does not exist (the web app gives a 404)."""
        api = mount_app_files(account)
        for router in (runs.router, artifacts.router, gateway.router, notification_routes.router):
            api.include_router(router)
        answers = []
        token = current_account_id.set(account.id)
        try:
            async with asgi_client(api) as client:
                for method, path in requests:
                    try:
                        answers.append((await client.request(method, path, json={})).status_code)
                    except ObjectNotFound:
                        answers.append("hidden")
        finally:
            current_account_id.reset(token)
        return answers

    hidden = await read(bo, reads)
    own = await read(ana, reads[:1])
    await druks_db.delete(row)
    await druks_db.flush()
    gone = await read(bo, reads[:1])

    assert hidden == ["hidden"] * len(reads)
    assert (own, gone) == ([200], ["hidden"])


async def test_only_the_owner_answers_a_run_on_a_row_with_a_sign_in(
    manifests, declared_services, druks_db
):
    ana, bo, row = await add_mailbox(manifests, druks_db, "mail_answers")
    run = await seed_run(
        druks_db,
        kind="mail_answers.sort_mail",
        subject=row,
        state="parked",
        input_gate="review",
        input_request={"approver": bo.username},
        account_id=ana.id,
    )

    with pytest.raises(AnswerNotAllowedError) as refused:
        await validate_in_app_answer(
            druks_db, run, account_id=bo.id, control="approve", answers={}, note=""
        )
    with pytest.raises(AnswerNotAllowedError) as nobody:
        await validate_in_app_answer(
            druks_db, run, account_id=None, control="approve", answers={}, note=""
        )

    owner_only = "Only the person who owns Ana@Example.com can answer this run."
    assert str(refused.value) == str(nobody.value) == owner_only


async def test_only_the_owner_finds_the_runs_of_a_row_with_a_sign_in_in_a_list(
    manifests, declared_services, druks_db
):
    ana, bo, row = await add_mailbox(manifests, druks_db, "mail_lists")
    going = await seed_run(druks_db, kind="mail_lists.sort_mail", subject=row, account_id=ana.id)
    await seed_run(
        druks_db,
        kind="mail_lists.sort_mail",
        state="parked",
        input_gate="review",
        input_request={"approver": bo.username, "presentation": "in_app"},
        account_id=ana.id,
    )

    async def list_open(account):
        api = mount_app_files(account)
        api.include_router(subjects.router)
        async with asgi_client(api) as client:
            answer = await client.get("/api/open-subjects")
        return [
            workflow["run"]
            for subject in answer.json()["subjects"]
            for workflow in subject["workflows"]
        ]

    async def list_waiting(account):
        return list(await druks_db.scalars(select(Run.id).where(Run.needs_answer_from(account))))

    agent = Agent(
        name="Mail sorter",
        description="Sorts mail",
        instructions="Sort.",
        skills=[],
        harness="claude",
        model="anthropic/claude-opus-4-7",
        owner_id=ana.id,
        is_private=False,
    )
    druks_db.add(agent)
    await druks_db.flush()
    chat = await Conversation.create(druks_db, account_id=ana.id, body="Sort", agent_id=agent.id)
    going.conversation_id = chat.id
    await druks_db.flush()

    async def list_agent_runs(account):
        runs = await Run.list_for_agent(
            druks_db, agent.id, account=account, kinds=["mail_lists.sort_mail"]
        )
        return [run.id for run in runs]

    assert (await list_open(ana), await list_open(bo)) == ([going.id], [])
    assert (await list_agent_runs(ana), await list_agent_runs(bo)) == ([going.id], [])
    assert await list_waiting(bo) == []


async def test_only_the_owner_finds_the_activity_of_a_row_with_a_sign_in(
    manifests, declared_services, druks_db
):
    ana, bo, row = await add_mailbox(manifests, druks_db, "mail_feed")
    await Event.announce(druks_db, row, "mailbox.sorted", {"summary": "sorted"})
    app = get_app("mail_feed")

    async def list_topics(account_id):
        history = Event.get_history(apps=[app], account_id=account_id)
        return list(await druks_db.scalars(history.with_only_columns(Event.type)))

    assert await list_topics(ana.id) == ["mailbox.sorted"]
    assert await list_topics(bo.id) == []


async def test_a_person_who_cannot_use_the_app_cannot_add_a_row(
    manifests, declared_services, druks_db
):
    await load_records(manifests, druks_db, "add_access", SHELVES)
    await Account.get_or_create(druks_db, "admin@example.com")
    member = await Account.get_or_create(druks_db, "member@example.com")
    await Team.create(druks_db, name="Shelves", member_ids=[], apps=["add_access"])

    async with asgi_client(mount_app_files(member)) as client:
        with pytest.raises(PermissionDenied):
            await client.post("/api/add_access/actions/records/shelf/add", json={"code": "a1"})


async def test_a_list_gives_the_newest_rows_part_by_part_with_their_links_and_no_long_text(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "list_pages")
    product = await add_row(druks_db, records.Product, {"name": "druks"})
    first = await add_row(
        druks_db,
        records.Peer,
        {"repo": "acme/one", "profile": "# One", "score": 12, "product": product, "tags": ["ai"]},
    )
    second = await add_row(druks_db, records.Peer, {"repo": "acme/two"})
    third = await add_row(druks_db, records.Peer, {"repo": "acme/three", "score": 1.5})
    await add_row(druks_db, records.Feature, {"_peer_id": first, "title": "Sandboxes"})

    async with asgi_client(mount_app_files()) as client:
        page = await client.get("/api/list_pages/actions/records/peer", params={"limit": 2})
        rest = await client.get(
            "/api/list_pages/actions/records/peer",
            params={"limit": 2, "before": page.json()["next_cursor"]},
        )

    assert [row["id"] for row in page.json()["rows"]] == [third, second]
    assert page.json()["next_cursor"] == second
    assert page.json()["rows"][0]["fields"]["score"] == 1.5
    assert page.json()["rows"][1]["fields"]["product"] is None
    assert rest.json() == {
        "rows": [
            {
                "id": first,
                "key": "acme/one",
                "owner": None,
                "fields": {
                    "repo": "acme/one",
                    "title": None,
                    "handle": None,
                    "stage": None,
                    "score": 12,
                    "active": None,
                    "due": None,
                    "product": {"id": product, "key": "druks"},
                    "tags": ["ai"],
                },
            }
        ],
        "next_cursor": None,
    }


async def test_a_list_gives_the_rows_of_a_key_or_whose_key_holds_a_text(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "list_keys")
    druks = await add_row(druks_db, records.Peer, {"repo": "getdruks/druks", "profile": "# Druks"})
    drukbox = await add_row(druks_db, records.Peer, {"repo": "getdruks/drukbox"})
    await add_row(druks_db, records.Peer, {"repo": "acme/site"})
    url = "/api/list_keys/actions/records/peer"

    async with asgi_client(mount_app_files()) as client:
        keyed = await client.get(url, params={"key": "getdruks/druks"})
        searched = await client.get(url, params={"search": "DRUKS"})
        unknown = await client.get(url, params={"key": "acme/none"})
        percent = await client.get(url, params={"search": "%"})
        refused = [await client.get(url, params={"limit": limit}) for limit in (0, 201)]

    assert [(row["id"], row["fields"]["profile"]) for row in keyed.json()["rows"]] == [
        (druks, "# Druks")
    ]
    assert [row["id"] for row in searched.json()["rows"]] == [drukbox, druks]
    assert "profile" not in searched.json()["rows"][0]["fields"]
    assert unknown.json() == {"rows": [], "next_cursor": None}
    assert percent.json()["rows"] == []
    assert [response.status_code for response in refused] == [422, 422]


async def test_a_list_gives_each_listed_row_of_a_key_with_the_row_that_lists_it(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "list_owners")
    peer = await add_row(druks_db, records.Peer, {"repo": "getdruks/druks"})
    product = await add_row(druks_db, records.Product, {"name": "druks"})
    by_peer = await add_row(druks_db, records.Feature, {"_peer_id": peer, "title": "Sandboxes"})
    by_product = await add_row(
        druks_db, records.Feature, {"_product_id": product, "title": "Sandboxes"}
    )

    async with asgi_client(mount_app_files()) as client:
        listed = await client.get(
            "/api/list_owners/actions/records/feature", params={"key": "Sandboxes"}
        )

    assert listed.json()["rows"] == [
        {
            "id": by_product,
            "key": "Sandboxes",
            "owner": {"record": "Product", "id": product, "key": "druks"},
            "fields": {"title": "Sandboxes"},
        },
        {
            "id": by_peer,
            "key": "Sandboxes",
            "owner": {"record": "Peer", "id": peer, "key": "getdruks/druks"},
            "fields": {"title": "Sandboxes"},
        },
    ]


LIST_SHAPES = """
records:
  - name: Score
    fields:
      - {name: points, type: number, key: true}
  - name: Memo
    fields:
      - {name: body, type: text}
  - name: Mark
    fields:
      - {name: body, type: text}
workflows:
  - name: read_memo
    record: Memo
    steps:
      - {name: read, run: "true"}
"""


async def test_a_list_reads_a_number_key_and_gives_no_key_to_a_record_with_no_key_field(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "list_shapes", LIST_SHAPES)
    whole = await add_row(druks_db, records.Score, {"points": 12})
    half = await add_row(druks_db, records.Score, {"points": 1.5})
    memo = await add_row(druks_db, records.Memo, {"body": "a"})
    mark = await add_row(druks_db, records.Mark, {"body": "b"})
    url = "/api/list_shapes/actions/records"

    async with asgi_client(mount_app_files()) as client:
        by_whole = await client.get(f"{url}/score", params={"key": 12})
        by_half = await client.get(f"{url}/score", params={"key": 1.5})
        searched = await client.get(f"{url}/score", params={"search": "1."})
        memos = await client.get(f"{url}/memo")
        marks = await client.get(f"{url}/mark")
        refused = [
            await client.get(f"{url}/{name}", params=params)
            for name in ("memo", "mark")
            for params in ({"key": "a"}, {"search": "a"})
        ]

    assert [(row["id"], row["key"]) for row in by_whole.json()["rows"]] == [(whole, "12")]
    assert [(row["id"], row["key"]) for row in by_half.json()["rows"]] == [(half, "1.5")]
    assert [row["id"] for row in searched.json()["rows"]] == [half]
    assert memos.json()["rows"] == [
        {"id": memo, "key": None, "owner": None, "fields": {"body": "a"}}
    ]
    assert marks.json()["rows"] == [
        {"id": mark, "key": None, "owner": None, "fields": {"body": "b"}}
    ]
    assert [response.status_code for response in refused] == [422] * 4


async def test_a_list_of_rows_with_a_sign_in_gives_only_the_rows_of_the_caller_by_login(
    manifests, declared_services, druks_db
):
    ana, bo = await load_mailboxes(manifests, druks_db, "list_mail")
    url = "/api/list_mail/actions/records/mailbox"
    async with call_as(ana) as client:
        added = await client.post(f"{url}/add", json={"account": "ana@example.com"})
    async with call_as(bo) as client:
        await client.post(f"{url}/add", json={"account": "bo@example.com"})
        refused = await client.get(url, params={"key": "bo@example.com"})
    async with call_as(ana) as client:
        listed = await client.get(url)

    sign_in = await druks_db.scalar(select(VaultSecret.id).where(VaultSecret.account_id == ana.id))
    assert listed.json() == {
        "rows": [
            {
                "id": added.json()["id"],
                "key": "Ana@Example.com",
                "owner": None,
                "fields": {"account": "Ana@Example.com", "label": None},
            }
        ],
        "next_cursor": None,
    }
    assert sign_in not in listed.text
    assert refused.status_code == 422


async def test_a_person_who_cannot_use_the_app_cannot_list_its_rows(
    manifests, declared_services, druks_db
):
    await load_records(manifests, druks_db, "list_access", SHELVES)
    await Account.get_or_create(druks_db, "admin@example.com")
    member = await Account.get_or_create(druks_db, "member@example.com")
    await Team.create(druks_db, name="Shelves", member_ids=[], apps=["list_access"])

    async with asgi_client(mount_app_files(member)) as client:
        with pytest.raises(PermissionDenied):
            await client.get("/api/list_access/actions/records/shelf")


async def test_an_edit_writes_only_the_fields_that_it_gives_and_moves_updated_at(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "edit_given", SHELVES)
    table = records.Book.__table__

    async with asgi_client(mount_app_files()) as client:
        shelf = await client.post("/api/edit_given/actions/records/shelf/add", json={"code": "a1"})
        book = await client.post(
            "/api/edit_given/actions/records/book/add", json={"title": "Dune", "shelf": "a1"}
        )
        # Druks keeps whole seconds, so the row takes an older time first.
        await druks_db.execute(update(table).values(updated_at=datetime(2026, 1, 1, tzinfo=UTC)))
        edited = await client.post(
            f"/api/edit_given/actions/records/book/{book.json()['id']}/edit",
            json={"stage": "read"},
        )

    row = (
        await druks_db.execute(
            select(table.c.title, table.c.stage, table.c.shelf, table.c.updated_at)
        )
    ).one()
    assert edited.json() == {"id": book.json()["id"], "started": [], "not_started": []}
    assert tuple(row[:3]) == ("Dune", "read", shelf.json()["id"])
    assert row.updated_at > datetime(2026, 1, 1, tzinfo=UTC)


async def test_an_edit_moves_a_row_to_the_list_that_its_link_names_and_null_empties_the_link(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "edit_links", SHELVES)
    table = records.Book.__table__

    async with asgi_client(mount_app_files()) as client:
        await client.post("/api/edit_links/actions/records/shelf/add", json={"code": "a1"})
        other = await client.post("/api/edit_links/actions/records/shelf/add", json={"code": "b2"})
        book = await client.post(
            "/api/edit_links/actions/records/book/add", json={"title": "Dune", "shelf": "a1"}
        )
        edit = f"/api/edit_links/actions/records/book/{book.json()['id']}/edit"
        await client.post(edit, json={"shelf": "b2"})
        moved = (await druks_db.execute(select(table.c.shelf, table.c["_shelf_id"]))).one()
        await client.post(edit, json={"shelf": None})

    emptied = (await druks_db.execute(select(table.c.shelf, table.c["_shelf_id"]))).one()
    assert tuple(moved) == (other.json()["id"], other.json()["id"])
    assert tuple(emptied) == (None, None)


async def test_an_edit_that_moves_a_row_to_a_list_that_has_its_key_is_refused(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "edit_taken", SHELVES)
    table = records.Book.__table__

    async with asgi_client(mount_app_files()) as client:
        for code in ["a1", "b2"]:
            await client.post("/api/edit_taken/actions/records/shelf/add", json={"code": code})
            book = await client.post(
                "/api/edit_taken/actions/records/book/add", json={"title": "Dune", "shelf": code}
            )
        refused = await client.post(
            f"/api/edit_taken/actions/records/book/{book.json()['id']}/edit", json={"shelf": "a1"}
        )

    assert refused.status_code == 409
    assert refused.json()["detail"] == (
        "The list that the edit moves the Book to has a Book with the key 'Dune'. Link "
        "another row, or give another key."
    )
    assert await druks_db.scalar(select(table.c.shelf).where(table.c.id == book.json()["id"]))


async def test_an_edit_refuses_a_field_that_is_not_editable(manifests, declared_services, druks_db):
    records = await load_records(manifests, druks_db, "edit_refused", SHELVES)

    async with asgi_client(mount_app_files()) as client:
        book = await client.post(
            "/api/edit_refused/actions/records/book/add", json={"title": "Dune"}
        )
        refused = await client.post(
            f"/api/edit_refused/actions/records/book/{book.json()['id']}/edit",
            json={"title": "Emma"},
        )

    assert refused.status_code == 422
    assert refused.json()["detail"][0]["loc"] == ["body", "title"]
    assert (await druks_db.scalars(select(records.Book.__table__.c.title))).all() == ["Dune"]


async def test_an_edit_a_remove_and_a_start_refuse_an_id_that_names_no_row(
    manifests, declared_services, druks_db
):
    await load_records(manifests, druks_db, "unknown_row", SHELVES)

    async with asgi_client(mount_app_files()) as client:
        edited = await client.post(
            "/api/unknown_row/actions/records/book/7/edit", json={"stage": "read"}
        )
        removed = await client.delete("/api/unknown_row/actions/records/book/7")
        started = await client.post(
            "/api/unknown_row/actions/records/book/7/workflows/read_book/start"
        )

    assert (
        edited.json()["detail"]
        == removed.json()["detail"]
        == started.json()["detail"]
        == ("Druks has no Book with the id 7. Give the id of a row.")
    )


async def test_a_start_reads_each_need_through_a_link_or_a_list(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "start_links", SHELVES)
    shelves = records.Shelf.__table__

    async with asgi_client(mount_app_files()) as client:
        top = await client.post("/api/start_links/actions/records/shelf/add", json={"code": "a1"})
        bare = await client.post("/api/start_links/actions/records/shelf/add", json={"code": "b2"})
        await druks_db.execute(update(shelves).where(shelves.c.code == "a1").values(label="Top"))
        book = await client.post(
            "/api/start_links/actions/records/book/add", json={"title": "Dune", "shelf": "a1"}
        )
        start = (
            f"/api/start_links/actions/records/book/{book.json()['id']}/workflows/read_book/start"
        )
        through_the_row = await client.post(start)
        through_the_call = await client.post(start, json={"shelf": "b2"})
        unknown = await client.post(start, json={"shelf": "zz"})
        listed = await client.post(
            f"/api/start_links/actions/records/shelf/{top.json()['id']}/workflows/sort_shelf/start"
        )
        unlisted = await client.post(
            f"/api/start_links/actions/records/shelf/{bare.json()['id']}/workflows/sort_shelf/start"
        )

    # The shelf of the row has a label, and the shelf that the call gives has none.
    assert through_the_row.status_code == listed.status_code == 202
    assert through_the_call.json()["detail"] == (
        "The workflow 'read_book' cannot start, because these needs are empty: "
        "'shelf.label'. Give each a value in the call or in the row, then start the "
        "workflow again."
    )
    assert unknown.json()["detail"] == (
        "'shelf' gives the key 'zz', and it names no row of 'Shelf'. Give the key of one row."
    )
    assert unlisted.json()["detail"] == (
        "The workflow 'sort_shelf' cannot start, because these needs are empty: 'books'. "
        "Give each a value in the call or in the row, then start the workflow again."
    )


async def test_a_start_of_a_workflow_with_no_record_reads_each_need_in_the_call(
    manifests, declared_services, druks_db
):
    await load_records(manifests, druks_db, "start_alone", SHELVES)

    async with asgi_client(mount_app_files()) as client:
        refused = await client.post("/api/start_alone/actions/workflows/count_shelves/start")
        started = await client.post(
            "/api/start_alone/actions/workflows/count_shelves/start", json={"floor": "two"}
        )

    assert refused.json()["detail"] == (
        "The workflow 'count_shelves' cannot start, because these needs are empty: 'floor'. "
        "Give each a value in the call, then start the workflow again."
    )
    assert started.status_code == 202


async def test_a_need_that_is_false_is_empty_and_the_number_0_is_not(
    manifests, declared_services, druks_db
):
    opening = """
  - name: open_shelves
    runs:
      onDemand: true
    needs: [is_open, count]
    inputs:
      - {name: is_open, type: boolean, optional: true}
      - {name: count, type: number, optional: true}
    steps:
      - {name: open, run: "true"}
"""
    await load_records(manifests, druks_db, "start_false", SHELVES + opening)

    async with asgi_client(mount_app_files()) as client:
        refused = await client.post(
            "/api/start_false/actions/workflows/open_shelves/start",
            json={"is_open": False, "count": 0},
        )

    assert refused.json()["detail"] == (
        "The workflow 'open_shelves' cannot start, because these needs are empty: 'is_open'. "
        "Give each a value in the call, then start the workflow again."
    )


async def test_a_start_that_leaves_out_a_required_input_with_a_default_takes_the_default(
    manifests, declared_services, druks_db, monkeypatch
):
    stock = """
  - name: stock_shelves
    runs:
      onDemand: true
    inputs:
      - {name: floor, type: text, default: ground}
      - {name: count, type: number, default: 0}
    steps:
      - {name: stock, run: "true"}
"""
    await load_records(manifests, druks_db, "start_defaults", SHELVES + stock)
    started = []

    async def start(inputs, subject=None):
        started.append(inputs)
        return "run-1"

    monkeypatch.setattr(get_workflow("start_defaults.stock_shelves"), "start", start)

    async with asgi_client(mount_app_files()) as client:
        answer = await client.post("/api/start_defaults/actions/workflows/stock_shelves/start")

    assert answer.status_code == 202
    assert started == [{"floor": "ground", "count": 0}]


async def test_a_remove_deletes_the_row_and_the_rows_it_lists_and_empties_a_link_to_them(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "remove_rows", SHELVES)
    books = records.Book.__table__
    loans = records.Loan.__table__

    async with asgi_client(mount_app_files()) as client:
        shelf = await client.post("/api/remove_rows/actions/records/shelf/add", json={"code": "a1"})
        book = await client.post(
            "/api/remove_rows/actions/records/book/add", json={"title": "Dune", "shelf": "a1"}
        )
        await druks_db.execute(insert(loans).values(reader="ana", book=book.json()["id"]))
        removed = await client.delete(
            f"/api/remove_rows/actions/records/shelf/{shelf.json()['id']}"
        )

    assert removed.status_code == 200
    assert not (await druks_db.scalars(select(records.Shelf.__table__.c.id))).all()
    assert not (await druks_db.scalars(select(books.c.id))).all()
    assert (await druks_db.execute(select(loans.c.reader, loans.c.book))).all() == [("ana", None)]


SAVED_PINGS = """
records:
  - name: Host
    fields:
      - {name: name, type: slug, key: true}
  - name: Ping
    fields:
      - {name: host, type: slug, key: true}
    saves:
      onEvent:
        pinger.pinged: {}
  - name: Memo
    fields:
      - {name: text, type: text, key: true}
workflows:
  - name: watch_host
    record: Host
    steps:
      - {name: watch, run: "true"}
  - name: answer_ping
    record: Ping
    steps:
      - {name: answer, run: "true"}
"""


SITES = """
records:
  - name: Site
    fields:
      - {name: repo, type: repository, key: true, editable: true}
      - {name: notes, type: markdown, editable: true}
workflows:
  - name: read_site
    record: Site
    runs:
      onRecordAdd: true
      onDemand: true
    inputs:
      - {name: repo, optional: true}
    steps:
      - {name: read, run: "true"}
  - name: compare_repos
    runs:
      onDemand: true
    inputs:
      - {name: repos, type: repository, many: true}
    steps:
      - {name: compare, run: "true"}
"""


def answer_repository(repo: str, status_code: int):
    """GitHub's answer to the read of ``repo`` with ``status_code``, as githubkit raises
    it."""
    request = httpx.Request("GET", f"https://api.github.com/repos/{repo}")
    return RequestFailed(Response(httpx.Response(status_code, request=request), Any))


@pytest.fixture
def github(monkeypatch):
    """GitHub with the App ``acme-druks``, which covers ``acme/site``. ``acme/secret`` is
    private, GitHub answers ``acme/down`` with a 503, and each other repository is
    public. GitHub names a repository in lower case. Give each repository that Druks
    read, in turn."""
    read = []

    async def get_client(repo):
        read.append(repo)
        if repo.lower() != "acme/site":
            raise GitHubAppNotInstalledError(repo, app="acme-druks")

        async def get_repository(repo):
            return {"full_name": repo.lower()}

        return SimpleNamespace(get_repository=get_repository)

    async def get_public_repository(repo):
        if repo == "acme/secret":
            raise answer_repository(repo, 404)
        if repo == "acme/down":
            raise answer_repository(repo, 503)
        return {"full_name": repo.lower()}

    monkeypatch.setattr(Github, "get_client", get_client)
    monkeypatch.setattr("druks.core.apis.github.get_public_repository", get_public_repository)
    return read


async def test_an_add_keeps_a_repository_as_github_names_it_and_one_repository_is_one_key(
    manifests, declared_services, druks_db, github
):
    records = await load_records(manifests, druks_db, "add_repos", SITES)
    sites = records.Site.__table__

    async with asgi_client(mount_app_files()) as client:
        covered = await client.post(
            "/api/add_repos/actions/records/site/add", json={"repo": "acme/site"}
        )
        public = await client.post(
            "/api/add_repos/actions/records/site/add", json={"repo": "PyThOn/CPython"}
        )
        again = await client.post(
            "/api/add_repos/actions/records/site/add", json={"repo": "ACME/Site"}
        )

    rows = (await druks_db.execute(select(sites.c.repo).order_by(sites.c.id))).scalars().all()
    assert (covered.status_code, public.status_code) == (201, 201)
    assert [each["workflow"] for each in covered.json()["started"]] == ["read_site"]
    assert rows == ["acme/site", "python/cpython"]
    assert again.json()["detail"] == "A Site with the key 'acme/site' exists. Give another key."


async def test_an_add_of_a_repository_that_github_does_not_find_or_does_not_answer_adds_no_row(
    manifests, declared_services, druks_db, github
):
    records = await load_records(manifests, druks_db, "add_unread_repos", SITES)
    sites = records.Site.__table__

    async with asgi_client(mount_app_files()) as client:
        secret = await client.post(
            "/api/add_unread_repos/actions/records/site/add", json={"repo": "acme/secret"}
        )
        down = await client.post(
            "/api/add_unread_repos/actions/records/site/add", json={"repo": "acme/down"}
        )

    assert (secret.status_code, down.status_code) == (422, 502)
    assert secret.json()["detail"] == (
        "Druks cannot read the repository 'acme/secret'. It does not exist, or it is private "
        "and the GitHub App acme-druks is not installed on it. Check the name, or install the "
        "App on the repository, and try again."
    )
    assert down.json()["detail"] == (
        "GitHub answered the read of the repository 'acme/down' with the status 503. Try "
        "again later."
    )
    assert (await druks_db.execute(select(sites.c.repo))).all() == []


async def test_with_no_github_app_druks_reads_a_repository_with_no_token(
    manifests, declared_services, druks_db, monkeypatch
):
    async def get_public_repository(repo):
        if repo == "acme/secret":
            raise answer_repository(repo, 404)
        return {"full_name": repo}

    monkeypatch.setattr("druks.core.apis.github.get_public_repository", get_public_repository)
    await load_records(manifests, druks_db, "add_appless_repos", SITES)

    async with asgi_client(mount_app_files()) as client:
        public = await client.post(
            "/api/add_appless_repos/actions/records/site/add", json={"repo": "acme/site"}
        )
        secret = await client.post(
            "/api/add_appless_repos/actions/records/site/add", json={"repo": "acme/secret"}
        )

    assert public.status_code == 201
    assert secret.json()["detail"] == (
        "Druks cannot read the repository 'acme/secret'. It does not exist, or it is private, "
        "and Druks reads a private repository only through the GitHub App of the "
        "installation. Check the name, or connect the GitHub App and install it on the "
        "repository, and try again."
    )


async def test_an_add_refuses_a_value_that_is_no_repository_and_does_not_ask_github(
    manifests, declared_services, druks_db, github
):
    await load_records(manifests, druks_db, "add_bad_repos", SITES)
    values = ["banana", "https://github.com/acme/site", "acme//site", "/site", ""]

    async with asgi_client(mount_app_files()) as client:
        refused = [
            await client.post("/api/add_bad_repos/actions/records/site/add", json={"repo": value})
            for value in values
        ]

    assert [
        (answer.json()["detail"][0]["loc"], answer.json()["detail"][0]["msg"]) for answer in refused
    ] == [
        (
            ["body", "repo"],
            f"'{value}' is no repository. Give it as 'owner/name', such as 'acme/site'.",
        )
        for value in values
    ]
    assert github == []


async def test_an_edit_reads_a_repository_that_it_gives_and_writes_the_name_that_github_gives(
    manifests, declared_services, druks_db, github
):
    records = await load_records(manifests, druks_db, "edit_repos", SITES)
    sites = records.Site.__table__

    async with asgi_client(mount_app_files()) as client:
        site = await client.post(
            "/api/edit_repos/actions/records/site/add", json={"repo": "acme/site"}
        )
        edit = f"/api/edit_repos/actions/records/site/{site.json()['id']}/edit"
        secret = await client.post(edit, json={"repo": "acme/secret"})
        renamed = await client.post(edit, json={"repo": "PyThOn/CPython"})
        reads = len(github)
        notes = await client.post(edit, json={"notes": "Read it."})

    assert secret.status_code == 422
    assert (renamed.status_code, notes.status_code) == (200, 200)
    assert (await druks_db.execute(select(sites.c.repo, sites.c.notes))).all() == [
        ("python/cpython", "Read it.")
    ]
    assert len(github) == reads


async def test_a_start_reads_each_repository_that_it_gives_name_by_name(
    manifests, declared_services, druks_db, github
):
    await load_records(manifests, druks_db, "start_repos", SITES)
    compare = "/api/start_repos/actions/workflows/compare_repos/start"

    async with asgi_client(mount_app_files()) as client:
        site = await client.post(
            "/api/start_repos/actions/records/site/add", json={"repo": "acme/site"}
        )
        start = (
            f"/api/start_repos/actions/records/site/{site.json()['id']}/workflows/read_site/start"
        )
        reads = len(github)
        from_the_row = await client.post(start)
        unread = len(github) == reads
        secret = await client.post(start, json={"repo": "acme/secret"})
        listed = await client.post(compare, json={"repos": ["acme/site", "PyThOn/CPython"]})
        one_secret = await client.post(compare, json={"repos": ["acme/site", "acme/secret"]})

    assert (from_the_row.status_code, listed.status_code) == (202, 202)
    assert unread
    assert (secret.status_code, one_secret.status_code) == (422, 422)
    assert "'acme/secret'" in one_secret.json()["detail"]
    assert github[-4:] == ["acme/site", "PyThOn/CPython", "acme/site", "acme/secret"]


def test_a_record_that_events_save_has_no_add_and_one_that_no_workflow_works_on_has_a_list(
    manifests, pinger
):
    (manifests / "hosts.yaml").write_text(
        APP_FILE.replace("peer_tracker", "add_routes") + SAVED_PINGS
    )

    loader.load_installed_apps()

    assert list(get_app("add_routes").operations()) == [
        "add_host",
        "list_host",
        "list_memo",
        "list_ping",
        "remove_host",
        "remove_ping",
        "stop_schedule",
        "pause_schedule",
    ]


@pytest.mark.skipif(
    not os.environ.get("DRUKS_TEST_APP_FILE"),
    reason="DRUKS_TEST_APP_FILE names no App file to load",
)
async def test_a_peer_added_with_its_product_shows_among_the_peers_of_the_product(
    manifests, declared_services, druks_db
):
    shutil.copy(os.environ["DRUKS_TEST_APP_FILE"], manifests)
    loader.load_installed_apps()
    connection = await druks_db.connection()
    await connection.run_sync(change_file_tables)
    [app] = [app for app in app_registry.all() if app.has_app_file]

    async with asgi_client(mount_app_files()) as client:
        product = await client.post(
            f"/api/{app.name}/actions/records/product/add", json={"repo": "getdruks/druks"}
        )
        peer = await client.post(
            f"/api/{app.name}/actions/records/peer/add",
            json={"repo": "getdruks/drukbox", "product": "getdruks/druks"},
        )
        # ``product`` is an input of scout_peer named like a field, so the start needs
        # none.
        started = await client.post(
            f"/api/{app.name}/actions/records/peer/{peer.json()['id']}/workflows/scout_peer/start"
        )

    assert {
        "add_peer",
        "add_product",
        "edit_product",
        "start_scout_peer",
        "start_scout_product",
    } <= set(app.operations())
    assert not {"edit_peer", "start_compare_peer"} & set(app.operations())
    assert started.status_code == 202
    table = sys.modules[f"{app.package}.manifest"].Peer.__table__
    owner = await druks_db.scalar(
        select(table.c["_product_id"]).where(table.c.id == peer.json()["id"])
    )
    assert owner == product.json()["id"]


PAGE_RECORDS = """
records:
  - name: Peer
    fields:
      - {name: repo, type: repository, key: true}
      - {name: title, type: text, editable: true}
      - {name: profile, type: markdown}
      - {name: score, type: number, editable: true}
      - {name: product, type: Product, editable: true}
      - {name: tags, type: text, many: true, editable: true}
      - {name: features, type: Feature, many: true}
  - name: Product
    fields:
      - {name: name, type: slug, key: true}
  - name: Feature
    fields:
      - {name: title, type: text, key: true}
      - {name: size, type: number}
workflows:
  - name: compare_peer
    record: Peer
    label: Compare again
    runs:
      onDemand: true
    inputs:
      - {name: depth, type: number, optional: true, default: 2}
      - {name: score}
    steps:
      - {name: compare, run: "true"}
  - name: watch_peer
    record: Peer
    steps:
      - {name: watch, run: "true"}
  - name: watch_product
    record: Product
    steps:
      - {name: watch, run: "true"}
"""


def read_row_page(page):
    """The parts of the page of a row: its live section by kind of block, and each form
    by its title."""
    [section, *rest] = page["blocks"]
    live = {}
    for block in section["blocks"]:
        live.setdefault(block["block"], []).append(block)
    forms = {block["title"]: block for block in rest if block["block"] == "form"}
    return section, live, forms


def read_cells(table):
    """Each row of ``table`` as its cells, a cell as its text, number or time, and the
    link of a cell with its address or its subject."""
    rows = []
    for row in table["rows"]:
        cells = []
        for cell in row["cells"]:
            shown = cell.get("text", cell.get("number", cell.get("when", cell["value"])))
            if cell.get("link"):
                shown = (shown, cell["link"]["url"] or cell["link"]["subject"]["subjectId"])
            cells.append(shown)
        rows.append(cells)
    return rows


async def test_the_page_of_a_row_shows_its_fields_its_lists_and_its_forms(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "row_page", PAGE_RECORDS)
    product = await add_row(druks_db, records.Product, {"name": "druks"})
    peer = await add_row(
        druks_db,
        records.Peer,
        {
            "repo": "getdruks/druks",
            "title": "Druks",
            "profile": "# Druks",
            "score": 12,
            "product": product,
            "tags": ["fast", "small"],
        },
    )
    await add_row(druks_db, records.Feature, {"title": "Runs", "size": 3, "_peer_id": peer})
    await add_row(druks_db, records.Feature, {"title": "Pages", "_peer_id": peer})

    async with call_as(await Account.get_or_create(druks_db, "ana@example.com")) as client:
        page = (await client.get(f"/api/row_page/pages/peer/{peer}")).json()

    section, live, forms = read_row_page(page)
    assert (page["title"], page["description"]) == ("getdruks/druks", "Peer")
    [remove] = page["controls"]
    assert (remove["operation"], remove["arguments"], remove["tone"], remove["link"]["url"]) == (
        "remove_peer",
        {"row_id": str(peer)},
        "danger",
        "/row_page",
    )
    assert remove["confirm"] == "Remove getdruks/druks? Its runs that are still going stop."
    assert (section["name"], section["follows"]) == (
        "row",
        {"subjectType": "peer", "subjectId": str(peer)},
    )
    [facts] = live["facts"]
    assert [
        (fact["label"], fact["value"].get("text", fact["value"].get("number")))
        for fact in facts["facts"]
    ] == [
        ("Status", None),
        ("Repo", "getdruks/druks"),
        ("Title", "Druks"),
        ("Score", 12),
        ("Product", "druks"),
        ("Tags", "fast, small"),
    ]
    assert facts["facts"][0]["value"]["value"] == "subject_status"
    assert facts["facts"][4]["value"]["link"]["subject"]["subjectId"] == str(product)
    [card] = live["card"]
    assert (card["title"], card["blocks"][0]["text"]) == ("Profile", "# Druks")
    assert len(live["gate_controls"]) == 1
    features, runs = live["table"]
    # A Feature is no subject, so its key opens no page and it has no status.
    assert (features["title"], [column["label"] for column in features["columns"]]) == (
        "Features",
        ["Title", "Size"],
    )
    assert read_cells(features) == [["Runs", 3], ["Pages", ""]]
    assert (runs["title"], read_cells(runs), runs["empty"]["title"]) == (
        "Runs",
        [],
        "No runs yet.",
    )
    edit = forms["Edit Peer"]
    assert (edit["action"]["operation"], edit["action"]["arguments"]) == (
        "edit_peer",
        {"row_id": str(peer)},
    )
    assert [(field["name"], field["value"]) for field in edit["fields"]] == [
        ("title", "Druks"),
        ("score", 12),
        ("product", "druks"),
        ("tags", "fast\nsmall"),
    ]
    start = forms["Compare peer"]
    assert (start["action"]["label"], start["action"]["operation"]) == (
        "Compare again",
        "start_compare_peer",
    )
    assert [
        (field["name"], field["value"], field["isRequired"], field["helpText"])
        for field in start["fields"]
    ] == [
        ("depth", 2, False, ""),
        ("score", None, False, "Leave it empty to keep the value of this row."),
        ("repeat", "", False, "A cron in your time zone. Fill it, then press Repeat."),
    ]
    [repeat] = start["extraActions"]
    assert (repeat["operation"], repeat["arguments"]) == (
        "repeat_compare_peer",
        {"row_id": str(peer)},
    )
    assert set(forms) == {"Edit Peer", "Compare peer"}


async def test_a_form_of_the_page_of_a_row_sends_an_empty_value_as_no_value(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "row_empty", PAGE_RECORDS)
    peer = await add_row(druks_db, records.Peer, {"repo": "getdruks/druks", "score": 12})

    async with asgi_client(mount_app_files()) as client:
        edited = await client.post(
            f"/api/row_empty/actions/records/peer/{peer}/edit", json={"score": ""}
        )
        started = await client.post(
            f"/api/row_empty/actions/records/peer/{peer}/workflows/compare_peer/start",
            json={"score": "", "depth": ""},
        )
        keyless = await client.post(
            f"/api/row_empty/actions/records/peer/{peer}/edit", json={"repo": ""}
        )

    assert edited.status_code == 200
    table = records.Peer.__table__
    assert await druks_db.scalar(select(table.c.score).where(table.c.id == peer)) is None
    assert started.status_code == 202
    assert keyless.status_code == 422


async def test_the_page_of_a_row_lists_its_latest_ten_runs_and_its_question(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "row_runs", PAGE_RECORDS)
    peer_id = await add_row(druks_db, records.Peer, {"repo": "getdruks/druks"})
    peer = await druks_db.get(records.Peer, peer_id)
    for _ in range(10):
        await seed_run(druks_db, kind="row_runs.watch_peer", subject=peer, state="finished")
    parked = await seed_run(
        druks_db,
        kind="row_runs.compare_peer",
        subject=peer,
        state="parked",
        input_gate="ask",
        input_request={"presentation": "in_app", "controls": ["approve"], "questions": []},
    )

    async with call_as(await Account.get_or_create(druks_db, "ana@example.com")) as client:
        page = (await client.get(f"/api/row_runs/pages/peer/{peer_id}")).json()

    _, live, _ = read_row_page(page)
    runs = live["table"][-1]
    rows = read_cells(runs)
    assert len(rows) == 10
    assert rows[0][:2] == [("Compare peer", f"/runs/{parked.id}"), "parked"]
    assert rows[1][0][0] == "Watch peer"
    assert live["gate_controls"][0]["status"]["gate"]


async def test_the_page_of_a_row_with_the_sign_in_of_another_person_is_empty(
    manifests, declared_services, druks_db
):
    ana, bo, row = await add_mailbox(manifests, druks_db, "mail_row_page")

    async with call_as(ana) as client:
        own = (await client.get(f"/api/mail_row_page/pages/mailbox/{row.id}")).json()
    async with call_as(bo) as client:
        page = (await client.get(f"/api/mail_row_page/pages/mailbox/{row.id}")).json()

    _, _, forms = read_row_page(own)
    assert own["title"] == "Ana@Example.com"
    [field] = forms["Edit Mailbox"]["fields"]
    assert (field["name"], forms["Sort mail"]["action"]["label"]) == ("label", "Start sort mail")
    assert page["title"] == f"No Mailbox with id {row.id}"
    assert page["blocks"][0]["block"] == "empty_state"


async def test_the_edit_form_of_a_row_starts_on_its_sign_in(manifests, declared_services, druks_db):
    editable = MAILBOXES.replace("key: true}", "key: true, editable: true}")
    await load_records(manifests, druks_db, "mail_edit_form", editable)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    await sign_in_to_gmail(druks_db, ana, "Ana@Example.com")

    async with call_as(ana) as client:
        added = await client.post(
            "/api/mail_edit_form/actions/records/mailbox/add", json={"account": "ana@example.com"}
        )
        page = (await client.get(f"/api/mail_edit_form/pages/mailbox/{added.json()['id']}")).json()

    _, _, forms = read_row_page(page)
    account = forms["Edit Mailbox"]["fields"][0]
    assert (account["name"], account["value"], account["field"]) == (
        "account",
        "Ana@Example.com",
        "select",
    )


async def test_the_key_of_a_row_on_the_home_page_opens_the_page_of_the_row(
    manifests, declared_services, druks_db
):
    await load_records(manifests, druks_db, "row_links", PAGE_RECORDS)
    app = get_app("row_links")

    pages = {page.name: page for page in app.pages()}
    link = ui.Link("Druks", subject=ui.Follows(subject_type="peer", subject_id="7"))

    assert {name: page.route for name, page in pages.items()} == {
        "peer": "/peer/{row_id}",
        "product": "/product/{row_id}",
    }
    assert link.get_address(app.name, app.pages()) == "/row_links/peer/7"
    assert app.pages() == list(pages.values())


async def test_a_page_of_the_python_package_for_a_record_replaces_the_page_of_its_rows(
    manifests, tmp_path, monkeypatch
):
    package = tmp_path / "plan_pages_code"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "pages.py").write_text(
        textwrap.dedent(
            """
            from druks import ui

            from plan_pages_code.manifest import Plan


            @ui.page("/plans/{plan_id}", subject=Plan)
            async def plan_detail(plan_id: int):
                return ui.Page("Plan")
            """
        )
    )
    monkeypatch.syspath_prepend(tmp_path)
    (manifests / "plans.yaml").write_text(
        PYTHON_APP_FILE.replace("vendor_review", "plan_pages")
        + "workflows:\n  - {name: check, record: Plan, steps: [{name: check, run: 'true'}]}\n"
        + "python: plan_pages_code\n"
    )
    loader.load_installed_apps()

    try:
        app = get_app("plan_pages")
        pages = app.pages()
        again = app.pages()
    finally:
        for name in [name for name in sys.modules if name.startswith("plan_pages_code")]:
            del sys.modules[name]

    assert [page.name for page in pages] == ["plan_detail"]
    assert again == pages


WORKFLOW_CARDS = """
  - name: stock_shelves
    label: Stock now
    runs:
      onDemand: true
    inputs:
      - {name: floor, type: text, default: ground}
      - name: crates
        many: true
        maxItems: 3
        default: [{size: 2, note: null}]
        fields:
          - {name: size, type: number}
          - {name: note, type: text, optional: true}
      - name: brief
        optional: true
        fields:
          - {name: goal, type: text}
    steps:
      - {name: stock, run: "true"}
  - name: nest_shelves
    runs:
      onDemand: true
    inputs:
      - name: rooms
        many: true
        fields:
          - name: walls
            many: true
            fields:
              - {name: width, type: number}
    steps:
      - {name: nest, run: "true"}
"""


def read_workflow_cards(page):
    """Each card of the section "Workflows" of ``page``, by its title."""
    section = next(block for block in page["blocks"] if block.get("name") == "workflows")
    return {block["title"]: block for block in section["blocks"] if block["block"] == "card"}


def read_card(card):
    """The facts of ``card`` as label and shown value, and its form or its text."""
    facts, rest = card["blocks"][0], card["blocks"][1]
    shown = [
        (
            fact["label"],
            fact["value"].get("text", fact["value"].get("when")),
            (fact["value"].get("link") or {}).get("url"),
        )
        for fact in facts["facts"]
    ]
    return shown, rest


async def test_the_home_page_lists_each_workflow_with_no_record_that_runs_on_demand(
    manifests, declared_services, druks_db
):
    await load_records(manifests, druks_db, "home_starts", SHELVES + WORKFLOW_CARDS)

    async with call_as(await Account.get_or_create(druks_db, "ana@example.com")) as client:
        empty = (await client.get("/api/home_starts/pages")).json()
        await seed_run(druks_db, kind="home_starts.count_shelves", state="finished")
        newest = await seed_run(druks_db, kind="home_starts.count_shelves")
        page = (await client.get("/api/home_starts/pages")).json()

    cards = read_workflow_cards(page)
    assert list(cards) == ["Count shelves", "Stock shelves", "Nest shelves"]
    assert read_card(read_workflow_cards(empty)["Count shelves"])[0] == [
        ("Latest run", "No runs yet.", None)
    ]
    facts, _ = read_card(cards["Count shelves"])
    assert facts[0] == ("Latest run", "running", f"/runs/{newest.id}")
    assert facts[1][0] == "Started"
    _, form = read_card(cards["Stock shelves"])
    assert form["action"] == {
        **form["action"],
        "label": "Stock now",
        "operation": "start_stock_shelves",
    }
    floor, crates, brief, repeat = form["fields"]
    assert (repeat["name"], repeat["placeholder"]) == ("repeat", "0 9 * * 1")
    [repeat_button] = form["extraActions"]
    assert (repeat_button["label"], repeat_button["operation"]) == (
        "Repeat",
        "repeat_stock_shelves",
    )
    assert (floor["field"], floor["value"], floor["isRequired"]) == ("text", "ground", True)
    assert (crates["field"], crates["isMany"], crates["maxRows"], crates["value"]) == (
        "rows",
        True,
        3,
        [{"size": 2, "note": None}],
    )
    assert [
        (column["name"], column["field"], column["isRequired"]) for column in crates["fields"]
    ] == [
        ("size", "number", True),
        ("note", "text", False),
    ]
    assert (brief["isMany"], brief["maxRows"], brief["value"]) == (False, None, [])
    _, nested = read_card(cards["Nest shelves"])
    assert nested == {
        **nested,
        "block": "text",
        "text": "Start it from Chat: a form cannot hold its inputs.",
    }


async def test_a_start_from_the_rows_of_a_form_gives_the_workflow_its_rows(
    manifests, declared_services, druks_db, monkeypatch
):
    await load_records(manifests, druks_db, "rows_start", SHELVES + WORKFLOW_CARDS)
    started = []

    async def start(inputs, subject=None):
        started.append(inputs)
        return "run-1"

    monkeypatch.setattr(get_workflow("rows_start.stock_shelves"), "start", start)
    path = "/api/rows_start/actions/workflows/stock_shelves/start"

    async with asgi_client(mount_app_files()) as client:
        answer = await client.post(
            path,
            json={
                "crates": [{"size": 1, "note": None}, {"size": 4, "note": "top"}],
                "brief": {"goal": "a"},
            },
        )
        # A form sends an empty cell as null.
        refused = await client.post(path, json={"crates": [{"size": None, "note": "a"}]})

    assert answer.status_code == 202
    assert started == [
        {
            "floor": "ground",
            "crates": [{"size": 1, "note": None}, {"size": 4, "note": "top"}],
            "brief": {"goal": "a"},
        }
    ]
    assert refused.json()["detail"][0]["loc"][:4] == ["body", "crates", 0, "size"]


async def test_the_add_form_and_the_start_form_of_a_row_hold_an_input_with_fields_as_rows(
    manifests, declared_services, druks_db, pinger
):
    records = await load_records(manifests, druks_db, "rows_forms", NO_FORMS)
    brief = await add_row(druks_db, records.Brief, {"topic": "dune"})

    async with asgi_client(mount_app_files()) as client:
        home = (await client.get("/api/rows_forms/pages")).json()
        row = (await client.get(f"/api/rows_forms/pages/brief/{brief}")).json()

    [_, sources] = read_form(home, "brief")["fields"]
    _, _, forms = read_row_page(row)
    assert (sources["name"], sources["field"]) == ("sources", "rows")
    assert read_form(home, "ping") is None
    assert "Write brief" not in forms


WORKFLOW_FILES = {
    "osv-scan-deps.yaml": """
apiVersion: druks/v1
kind: Workflow
name: osv-scan-deps
description: Scans the dependencies of a repository.
runs:
  onDemand: true
inputs:
  - {name: depth, type: number, default: 2}
steps:
  - {name: scan, run: "true"}
""",
    "nightly-sweep-repos.yaml": """
apiVersion: druks/v1
kind: Workflow
name: nightly-sweep-repos
steps:
  - {name: sweep, run: "true"}
""",
}


async def test_the_workflows_page_lists_each_workflow_file_that_runs_on_demand(
    manifests, declared_services, druks_db, monkeypatch
):
    for name, file in WORKFLOW_FILES.items():
        (manifests / name).write_text(file)
    loader.load_installed_apps()
    started = []

    async def start(inputs, subject=None):
        started.append(inputs)
        return "run-1"

    monkeypatch.setattr(get_workflow("osv-scan-deps"), "start", start)

    async with call_as(await Account.get_or_create(druks_db, "ana@example.com")) as client:
        page = (await client.get("/api/core/pages/workflows")).json()
        posted = await client.post("/api/workflows/osv-scan-deps/start")

    [card] = page["blocks"]
    assert (page["title"], card["title"], card["description"]) == (
        "Workflows",
        "Osv scan deps",
        "Scans the dependencies of a repository.",
    )
    _, form = read_card(card)
    assert (form["action"]["label"], form["fields"][0]["value"]) == ("Start osv scan deps", 2)
    operation = get_app("core").operations()["start_osv_scan_deps"]
    assert (operation.method, operation.path) == ("POST", "/api/workflows/osv-scan-deps/start")
    assert "start_nightly_sweep_repos" not in get_app("core").operations()
    assert posted.status_code == 202
    assert started == [{"depth": 2}]


async def test_the_workflows_page_with_no_workflow_file_says_so(manifests, druks_db):
    loader.load_installed_apps()

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/core/pages/workflows")).json()

    assert page["blocks"][0]["block"] == "empty_state"


async def test_the_newest_run_of_a_workflow_is_the_newest_that_the_caller_may_see(
    manifests, declared_services, druks_db
):
    ana, bo, row = await add_mailbox(manifests, druks_db, "mail_latest")
    shared = await seed_run(druks_db, kind="mail_latest.sort_mail", subject=row, account_id=bo.id)
    owned = await seed_run(druks_db, kind="mail_latest.sort_mail", subject=row, account_id=ana.id)

    for_ana = await Run.get_latest_for_kinds(druks_db, ["mail_latest.sort_mail"], ana.id)
    for_bo = await Run.get_latest_for_kinds(druks_db, ["mail_latest.sort_mail"], bo.id)

    assert for_ana["mail_latest.sort_mail"].id == owned.id
    assert for_bo["mail_latest.sort_mail"].id == shared.id


def mount_with_tools(account) -> FastAPI:
    """``mount_app_files`` called by ``account``, with the names of its agent tools, as
    the MCP surface gives them. A repeat saves only the name of one of those tools. The
    request reads the account in its own session, as it does in Druks."""

    async def caller(session: SessionDep) -> Account:
        return await session.get(Account, account.id)

    api = mount_app_files(account)
    api.dependency_overrides[current_account] = caller
    create_mcp_app(api)
    return api


@pytest.fixture
def dbos_schedules(monkeypatch):
    """Keep DBOS out of the schedules that a repeat makes: an apply does nothing, and each
    schedule is active. Gives the delete of a DBOS schedule, which does nothing."""
    monkeypatch.setattr("druks.manifests.actions.apply_schedule", AsyncMock())
    monkeypatch.setattr(
        "dbos.DBOS.list_schedules_async",
        AsyncMock(
            side_effect=lambda **query: [
                {"schedule_name": name, "status": "ACTIVE"}
                for name in query["schedule_name_prefix"]
            ]
        ),
    )
    deleted = AsyncMock()
    monkeypatch.setattr("dbos.DBOS.delete_schedule_async", deleted)
    return deleted


async def test_a_repeat_saves_a_schedule_of_the_start_that_reports_in_a_chat_of_its_own(
    manifests, declared_services, druks_db, dbos_schedules, monkeypatch
):
    records = await load_records(manifests, druks_db, "row_repeat", PAGE_RECORDS)
    peer = await add_row(druks_db, records.Peer, {"repo": "getdruks/druks"})
    other = await add_row(druks_db, records.Peer, {"repo": "getdruks/other"})
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    started = []

    async def start(inputs, subject=None):
        started.append(inputs)
        return "run-1"

    monkeypatch.setattr(get_workflow("row_repeat.compare_peer"), "start", start)
    api = mount_with_tools(ana)
    path = f"/api/row_repeat/actions/records/peer/{peer}/workflows/compare_peer"
    weekly = {"repeat": "0 9 * * 1"}

    async with asgi_client(api) as client:
        repeated = await client.post(f"{path}/repeat", json={"depth": 3, "score": "", **weekly})
        await client.post(
            f"/api/row_repeat/actions/records/peer/{other}/workflows/compare_peer/repeat",
            json=weekly,
        )
        once = await client.post(f"{path}/start", json=weekly)
    async with call_as(ana) as client:
        page = (await client.get(f"/api/row_repeat/pages/peer/{peer}")).json()

    schedule = await druks_db.get(Schedule, repeated.json())
    assert (schedule.tool, schedule.arguments, schedule.cron) == (
        "row_repeat_start_compare_peer",
        {"depth": 3, "row_id": peer},
        "0 9 * * 1",
    )
    assert schedule.tool in api.state.agent_tools.values()
    chat = schedule.conversation
    assert (chat.kind, chat.source, chat.agent_id, chat.title, chat.account_id) == (
        ConversationKind.SCHEDULE,
        ConversationSource.WEB,
        None,
        "Compare peer",
        ana.id,
    )
    assert (once.status_code, len(started)) == (202, 1)
    assert await druks_db.scalar(select(func.count()).select_from(Schedule)) == 2
    [repeats] = [block for block in page["blocks"] if block.get("title") == "Repeats"]
    assert [row[:4] for row in read_cells(repeats)] == [
        ["0 9 * * 1", ANY, ("A chat", f"/chat/{chat.id}"), "depth: 3"]
    ]


async def test_a_repeat_with_no_cron_is_refused_and_saves_nothing(
    manifests, declared_services, druks_db, dbos_schedules
):
    await load_records(manifests, druks_db, "empty_repeat", SHELVES)
    ana = await Account.get_or_create(druks_db, "ana@example.com")

    async with asgi_client(mount_with_tools(ana)) as client:
        with pytest.raises(exceptions.ValidationError, match="'' is not a cron"):
            await client.post(
                "/api/empty_repeat/actions/workflows/count_shelves/repeat",
                json={"floor": "one", "repeat": ""},
            )

    assert not (await druks_db.scalars(select(Schedule))).all()


async def test_a_remove_stops_the_repeats_of_the_row_and_of_the_rows_it_lists(
    manifests, declared_services, druks_db, dbos_schedules
):
    await load_records(manifests, druks_db, "remove_repeats", SHELVES)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    actions = "/api/remove_repeats/actions/records"

    async with asgi_client(mount_with_tools(ana)) as client:
        shelf = (await client.post(f"{actions}/shelf/add", json={"code": "a1"})).json()["id"]
        kept = (await client.post(f"{actions}/shelf/add", json={"code": "b2"})).json()["id"]
        book = await client.post(f"{actions}/book/add", json={"title": "Dune", "shelf": "a1"})
        for workflow in [
            f"shelf/{shelf}/workflows/sort_shelf",
            f"book/{book.json()['id']}/workflows/read_book",
            f"shelf/{kept}/workflows/sort_shelf",
        ]:
            await client.post(f"{actions}/{workflow}/repeat", json={"repeat": "0 9 * * 1"})
        await client.delete(f"{actions}/shelf/{shelf}")

    active = await druks_db.scalars(select(Schedule.arguments).where(Schedule.is_active))
    assert active.all() == [{"row_id": kept}]
    assert dbos_schedules.await_count == 2


async def test_a_start_form_lists_the_own_repeats_to_a_member_and_every_repeat_to_an_admin(
    manifests, declared_services, druks_db, dbos_schedules
):
    await load_records(manifests, druks_db, "home_repeats", SHELVES)
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    bo = await Account.get_or_create(druks_db, "bo@example.com")
    for account, floor in [(ana, "one"), (bo, "two")]:
        async with asgi_client(mount_with_tools(account)) as client:
            await client.post(
                "/api/home_repeats/actions/workflows/count_shelves/repeat",
                json={"floor": floor, "repeat": "0 9 * * 1"},
            )
    cards = {}
    for account in (ana, admin):
        async with call_as(account) as client:
            page = (await client.get("/api/home_repeats/pages")).json()
        cards[account.id] = read_workflow_cards(page)["Count shelves"]

    _, form, own = cards[ana.id]["blocks"]
    assert [field["name"] for field in form["fields"]] == ["floor", "repeat"]
    assert [column["label"] for column in own["columns"]] == [
        "Repeat",
        "Next run",
        "Reports to",
        "Inputs",
        "",
    ]
    assert [row[3] for row in read_cells(own)] == ["floor: one"]
    controls = own["rows"][0]["cells"][-1]["controls"]
    [schedule_id] = {control["arguments"]["schedule_id"] for control in controls}
    assert [
        (control["label"], control["operation"], control["confirm"]) for control in controls
    ] == [
        ("Pause", "pause_schedule", ""),
        ("Stop", "stop_schedule", "Stop this repeat? Its runs that already started go on."),
    ]
    assert controls[0]["arguments"] == {"schedule_id": schedule_id, "isEnabled": False}
    assert {"pause_schedule", "stop_schedule"} <= set(get_app("home_repeats").operations())
    every = cards[admin.id]["blocks"][2]
    assert [column["label"] for column in every["columns"]][4] == "Owner"
    assert sorted((row[2], row[3], row[4]) for row in read_cells(every)) == [
        ("A chat", "floor: one", ana.username),
        ("A chat", "floor: two", bo.username),
    ]


async def test_a_repeat_of_a_workflow_file_calls_its_start_tool_and_shows_on_the_workflows_page(
    manifests, declared_services, druks_db, dbos_schedules
):
    for name, file in WORKFLOW_FILES.items():
        (manifests / name).write_text(file)
    loader.load_installed_apps()
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    api = mount_with_tools(ana)

    async with asgi_client(api) as client:
        repeated = await client.post(
            "/api/workflows/osv-scan-deps/repeat", json={"repeat": "0 9 * * 1"}
        )
    async with call_as(ana) as client:
        page = (await client.get("/api/core/pages/workflows")).json()

    schedule = await druks_db.get(Schedule, repeated.json())
    assert (schedule.tool, schedule.arguments) == ("start_osv_scan_deps", {"depth": 2})
    assert schedule.tool in api.state.agent_tools.values()
    [card] = page["blocks"]
    assert [row[3] for row in read_cells(card["blocks"][2])] == ["depth: 2"]
    operations = get_app("core").operations()
    assert (operations["repeat_osv_scan_deps"].path, operations["stop_schedule"].path) == (
        "/api/workflows/osv-scan-deps/repeat",
        "/api/schedules/{schedule_id}",
    )
