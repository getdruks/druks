"""The upgrade of an installation that has its manifest files in a folder, as the operator
does it: ``druks init-db``, then ``druks apps``, each in a process of its own."""

import json
import os
import subprocess
import sys
from pathlib import Path

import psycopg
import pytest
from alembic import command
from dbos import run_dbos_database_migrations
from druks.database import get_core_config
from druks.manifests import check
from druks.testing import TEST_DATABASE_URL
from sqlalchemy.engine import make_url

URL = make_url(TEST_DATABASE_URL).set(database=f"{make_url(TEST_DATABASE_URL).database}_upgrade")
# The head of the release before Druks kept the manifest files in Postgres.
BEFORE = "e3b7a1c94d52"

HELLO = """\
apiVersion: druks/v1
kind: Workflow
name: say-hello
runs: {onDemand: true}
steps: [{name: hello, run: "echo hello"}]
"""
BYE = HELLO.replace("hello", "goodbye")
VENDORS = """\
apiVersion: druks/v1
kind: App
name: track_vendors
records:
  - name: Vendor
    fields:
      - {name: title, type: text, key: true}
"""
AGENT = """\
---
apiVersion: druks/v1
kind: Agent
name: release-manager
label: Release manager
description: Looks after each release.
---
Look after the release.
"""


@pytest.fixture
def old_database():
    """An empty database with the tables of ``BEFORE``, and those of DBOS."""
    dsn = URL.set(drivername="postgresql").render_as_string(hide_password=False)
    admin = URL.set(drivername="postgresql", database="postgres")
    with psycopg.connect(
        admin.render_as_string(hide_password=False), autocommit=True
    ) as connection:
        connection.execute(f"DROP DATABASE IF EXISTS {URL.database} WITH (FORCE)")
        connection.execute(f"CREATE DATABASE {URL.database}")
        run_dbos_database_migrations(dsn, schema="dbos")
        command.upgrade(get_core_config(URL.render_as_string(hide_password=False)), BEFORE)
        with psycopg.connect(dsn, autocommit=True) as database:
            yield database
        connection.execute(f"DROP DATABASE {URL.database} WITH (FORCE)")


# A start and a stop of the worker, which cancels the runs whose file changed.
START = """
import asyncio
from druks.api.server import app

async def start():
    async with app.router.lifespan_context(app):
        pass

asyncio.run(start())
"""


# A save of an agent whose transaction stays open while a save of a file starts, then the two
# the other way round.
SAVES = """
import asyncio

from druks.api.server import app
from druks.accounts.models import Account
from druks.agents.models import Agent
from druks.catalog.files import FileSet
from druks.database import session_scope
from druks.manifests.commands import open_database
from druks.manifests.files import ManifestFile

async def save_agent(description, hold):
    async with session_scope() as session:
        editor = await session.get(Account, "op")
        agent = await Agent.get_for_name(session, "Release manager")
        await agent.update(session, editor=editor, description=description)
        await asyncio.sleep(hold)

async def save_file(old, new):
    async with session_scope() as session:
        editor = await session.get(Account, "op")
        file = ManifestFile.get(await FileSet.current(session), "say-hello.yaml")
    await ManifestFile.update(
        "say-hello.yaml", file.text.replace(old, new), file.changed_at, editor
    )

async def save_both(first, second):
    task = asyncio.create_task(first)
    await asyncio.sleep(0.5)
    await second
    await task

async def main():
    async with open_database():
        await save_both(save_agent("One.", hold=2), save_file("echo hello", "echo one"))
        await save_both(save_file("echo one", "echo two"), save_agent("Two.", hold=0))

asyncio.run(main())
"""


def druks(data_dir: Path, *arguments: str, is_refused: bool = False) -> str:
    """Run ``druks`` on the database, and return what it prints."""
    return run(data_dir, "-m", "druks.cli", *arguments, is_refused=is_refused)


def run(data_dir: Path, *arguments: str, is_refused: bool = False) -> str:
    config = data_dir / "druks.toml"
    done = subprocess.run(
        [sys.executable, *arguments],
        env=os.environ
        | {
            "DRUKS_DATABASE_URL": URL.render_as_string(hide_password=False),
            "DRUKS_DATA_DIR": str(data_dir),
            "DRUKS_ROLE": "worker",
        }
        | ({"DRUKS_CONFIG": str(config)} if config.exists() else {}),
        capture_output=True,
        text=True,
        check=False,
    )
    assert bool(done.returncode) == is_refused, done.stderr
    return done.stdout + done.stderr if is_refused else done.stdout


def add_operator(database) -> None:
    database.execute(
        "INSERT INTO accounts (id, username, is_default, created_at, timezone, theme, role) "
        "VALUES ('op', 'op@example.com', true, now(), 'UTC', 'system', 'admin')"
    )


def add_run(database, run_id: str, kind: str, started_on: str) -> None:
    """A live run from before the upgrade, which started on the file ``started_on``."""
    database.execute(
        "INSERT INTO durable_runs (id, kind, account_id, created_at) VALUES (%s, %s, 'op', now())",
        (run_id, kind),
    )
    database.execute(
        "INSERT INTO dbos.workflow_status (workflow_uuid, status, attributes) "
        "VALUES (%s, 'PENDING', %s)",
        (run_id, json.dumps({"fingerprint": started_on})),
    )


def read_states(database) -> dict[str, str]:
    """The state of each run."""
    rows = database.execute("SELECT workflow_uuid, status FROM dbos.workflow_status")
    return dict(rows.fetchall())


def read_files(database) -> dict[str, str]:
    """The text of each installed file, by file name."""
    rows = database.execute(
        "SELECT file_name, text FROM installation "
        "JOIN release_files ON release_id = current_release "
        "JOIN manifest_texts USING (digest) WHERE origin = 'folder'"
    )
    return dict(rows.fetchall())


def test_an_upgrade_reads_the_folder_once_and_keeps_the_live_runs(old_database, tmp_path):
    folder = tmp_path / "manifests"
    folder.mkdir()
    installed = {
        "say-hello.yaml": HELLO,
        "track-vendors.yaml": VENDORS,
        "release-manager.md": AGENT,
    }
    for name, text in installed.items():
        (folder / name).write_text(text)
    add_operator(old_database)
    fingerprint = check.parse_file(folder / "say-hello.yaml", HELLO).get_fingerprint({})
    for run_id, kind, started_on in (
        ("same", "say-hello", fingerprint),
        ("changed", "say-hello", "another file"),
        ("gone", "removed-long-ago", "no file"),
    ):
        add_run(old_database, run_id, kind, started_on)

    druks(tmp_path, "init-db")

    def read_pointer() -> tuple:
        return old_database.execute(
            "SELECT current_release, generation FROM installation"
        ).fetchone()

    assert read_files(old_database) == installed
    assert old_database.execute("SELECT to_regclass('track_vendors_vendor')").fetchone()[0]
    # A run from before the upgrade names no release.
    releases = old_database.execute("SELECT DISTINCT release_id FROM durable_runs")
    assert releases.fetchall() == [(None,)]

    # Nothing reads the folder again. The first start cancels the runs whose file is another
    # one in the release, or none.
    first = read_pointer()
    (folder / "say-hello.yaml").write_text(BYE)
    druks(tmp_path, "init-db")
    run(tmp_path, "-c", START)
    assert (read_files(old_database), read_pointer()) == (installed, first)
    assert (
        read_states(old_database).items()
        >= {
            "same": "PENDING",
            "changed": "CANCELLED",
            "gone": "CANCELLED",
        }.items()
    )

    added = druks(tmp_path, "apps", "install", str(folder))
    assert added.startswith(
        "Added say-hello.yaml (Workflow say-goodbye)\nRemoved say-hello.yaml (Workflow say-hello)\n"
    )
    assert read_files(old_database) == installed | {"say-hello.yaml": BYE}
    # A change that the rows of an App file do not fit is refused before ``druks init-db``.
    old_database.execute("INSERT INTO track_vendors_vendor (title) VALUES ('Acme')")
    (folder / "track-vendors.yaml").write_text(VENDORS.replace("type: text", "type: number"))
    refused = druks(tmp_path, "apps", "install", str(folder), is_refused=True)
    assert "track-vendors.yaml: " in refused
    assert read_files(old_database) == installed | {"say-hello.yaml": BYE}
    druks(tmp_path, "apps", "export", str(tmp_path / "old"), "--release", first[0])
    assert {path.name: path.read_text() for path in (tmp_path / "old").iterdir()} == installed


@pytest.mark.parametrize("has_table", [True, False])
def test_init_db_says_what_to_do_about_a_first_folder_that_it_refuses(
    old_database, tmp_path, has_table
):
    folder = tmp_path / "manifests"
    folder.mkdir()
    given = {
        "say-hello.yaml": HELLO.replace("steps:", "stops:"),
        "track-vendors.yaml": VENDORS,
        "release-manager.md": AGENT.replace("label: Release manager\n", ""),
    }
    for name, text in given.items():
        (folder / name).write_text(text)
    if has_table:
        # Druks does not start without the app of this table.
        (tmp_path / "druks.toml").write_text("[apps.track_vendors]\nenabled = true\n")
    add_operator(old_database)
    fingerprint = check.parse_file(folder / "say-hello.yaml", HELLO).get_fingerprint({})
    add_run(old_database, "same", "say-hello", fingerprint)

    # The second one reads no folder, and says the same.
    for _ in range(2):
        printed = druks(tmp_path, "init-db", is_refused=has_table)
        assert "not installed: say-hello.yaml, track-vendors.yaml." in printed
        assert "say-hello.yaml: stops: The format has no key 'stops' here." in printed
        assert f"run `druks apps install {folder}` and `druks init-db`." in printed
        assert ("Until then Druks does not start" in printed) == has_table
        assert "Remove [apps.track_vendors]" not in printed
    assert read_files(old_database).keys() == {"release-manager.md"}
    if not has_table:
        run(tmp_path, "-c", START)

    # One file at a time, and the Agent file stays wrong.
    (folder / "say-hello.yaml").write_text(HELLO)
    druks(tmp_path, "apps", "install", str(folder / "say-hello.yaml"))
    assert "not installed: track-vendors.yaml." in druks(tmp_path, "init-db", is_refused=has_table)
    added = druks(tmp_path, "apps", "install", str(folder))
    assert "Added track-vendors.yaml (App track_vendors)" in added
    assert "These problems are not new, and they stay:\n    release-manager.md: label: " in added
    assert "does not start" not in added
    assert not druks(tmp_path, "init-db")
    run(tmp_path, "-c", START)
    assert read_files(old_database) == given | {"say-hello.yaml": HELLO}
    assert read_states(old_database)["same"] == "PENDING"


def test_a_save_of_an_agent_and_a_save_of_a_file_each_keep_the_change_of_the_other(
    old_database, tmp_path
):
    folder = tmp_path / "manifests"
    folder.mkdir()
    (folder / "say-hello.yaml").write_text(HELLO)
    (folder / "release-manager.md").write_text(AGENT)
    add_operator(old_database)
    druks(tmp_path, "init-db")
    run(tmp_path, "-c", START)

    run(tmp_path, "-c", SAVES)

    files = read_files(old_database)
    assert files["say-hello.yaml"] == HELLO.replace("echo hello", "echo two")
    assert "description: Two." in files["release-manager.md"]
    # Each release comes from the one before it, so no save lost to another one.
    releases = old_database.execute(
        "SELECT id, parent_id, state FROM releases ORDER BY created_at, id"
    ).fetchall()
    assert len(releases) == 5
    assert [parent for _, parent, _ in releases] == [None, *(each[0] for each in releases[:-1])]
    assert {state for _, _, state in releases} == {"live"}
