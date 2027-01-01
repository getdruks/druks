"""The changes of the tables of an App file that an app server lists and core runs, and the move of
the tables from the core database to the apps database."""

# A test takes a fixture of test_app_server as a parameter of the same name.
# ruff: noqa: F811

import asyncio
import os
from types import SimpleNamespace

import pytest
import pytest_asyncio
from druks import alembic_support
from druks.accounts.models import Account
from druks.app_server import constants
from druks.app_server.install import table_changes, table_sql
from druks.app_server.install.database import get_app_server_login_name, get_tables_login_url
from druks.apps.loader import load_app
from druks.files import File
from druks.manifests.exceptions import TableChangeError
from druks.manifests.tables import list_table_changes
from druks.registry import get_app
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from pydantic import SecretStr
from sqlalchemy import NullPool, delete, inspect, text, update
from sqlalchemy.ext.asyncio import create_async_engine
from test_app_server import apps_engine  # noqa: F401 -- a fixture
from test_manifest_apps import add_row, load_records

BOARDS = """
records:
  - name: Board
    fields:
      - {name: title, type: text, key: true}
      - {name: owner, type: user}
      - {name: photo, type: file}
      - {name: size, type: number}
      - {name: tags, type: text, many: true}
      - {name: lead, type: Card}
      - {name: cards, type: Card, many: true}
  - name: Card
    fields:
      - {name: name, type: text, key: true}
      - {name: due_at, type: time}
  - name: Mailbox
    fields:
      - {name: account, type: gmail, key: true}
"""


@pytest_asyncio.fixture
async def apps(apps_engine):
    """A connection of the login of the tables to the apps database, as core opens it for the
    SQL of an app server. Its transaction ends with the test."""
    settings = SimpleNamespace(
        apps_database_url=SecretStr(apps_engine.url.render_as_string(hide_password=False)),
        secrets_key=SecretStr(os.environ["DRUKS_SECRETS_KEY"]),
    )
    engine = create_async_engine(get_tables_login_url(settings), poolclass=NullPool)
    async with engine.connect() as connection:
        yield connection
        await connection.rollback()
    await engine.dispose()


@pytest_asyncio.fixture
async def boards(manifests, declared_services, druks_db, monkeypatch):
    """Two boards of the app ``boards`` that list a card with the same key, and a mailbox."""
    records = await load_records(manifests, druks_db, "boards", BOARDS)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    photo = await File.create(
        name="a.png", content_type="image/png", content=b"a", app="boards", uploaded_by=None
    )
    sign_in = await VaultSecret.connect(
        druks_db,
        Audience.service("gmail"),
        account_id=ana.id,
        refresh_token="refresh",
        scopes=[],
        identity={"email": "ana@example.com"},
    )
    # The move copies the photos in more than one group.
    other_photo = await File.create(
        name="b.png", content_type="image/png", content=b"b", app="boards", uploaded_by=None
    )
    monkeypatch.setattr(table_changes, "_IDS_IN_ONE_READ", 1)
    board = records.Board.__table__
    for title, picture in (("North", photo), ("South", other_photo)):
        row = {
            "title": title,
            "owner": ana.id,
            "photo": picture,
            "size": 1.1,
            "tags": ["a\\b", "\t"],
        }
        board_id = await add_row(druks_db, records.Board, row)
        card = {records.Board.record.link_column: board_id, "name": "Same"}
        card_id = await add_row(druks_db, records.Card, card)
        await druks_db.execute(update(board).where(board.c.id == board_id).values(lead=card_id))
    await add_row(druks_db, records.Mailbox, {"account": sign_in.id})
    return records


async def read_tables(connection) -> dict:
    """The rows of each table of the app, and its links and unique rules."""
    found = {}
    for table in ("boards_board", "boards_card", "boards_mailbox"):
        rows = await connection.scalars(
            text(f"SELECT to_jsonb({table}) FROM {table} ORDER BY to_jsonb({table}) ->> 'id'")
        )
        found[table] = (
            rows.all(),
            *await connection.run_sync(
                lambda sync, table=table: (
                    sorted(inspect(sync).get_foreign_keys(table), key=str),
                    inspect(sync).get_unique_constraints(table),
                )
            ),
        )
    return found


async def bring_tables(
    core, apps, app: str = "boards", app_names: tuple[str, ...] = ("boards",)
) -> list[dict]:
    """List the changes of ``app`` as an app server does, and run them as core does."""
    listed = await apps.run_sync(table_sql.list_app_file_changes)
    changes = [change for change in listed["changes"] if change["app"] == app]
    table_changes.check_table_changes(changes, [app], set(app_names) | {app})
    await table_changes.apply_table_changes(core, apps, changes, set(app_names))
    return changes


async def test_the_tables_of_an_app_file_move_with_their_rows(druks_db, apps, boards):
    core = await druks_db.connection()
    card = boards.Card.__table__
    newest = await add_row(druks_db, boards.Card, {"name": "Newest"})
    await druks_db.execute(delete(card).where(card.c.id == newest))
    before = await read_tables(core)

    changes = await bring_tables(core, apps)

    assert {change["kind"] for change in changes} == {"create_table"}
    assert await read_tables(apps) == before
    assert len(before["boards_card"][0]) == 2
    assert await read_tables(core) == before
    copied = await apps.execute(
        text(
            "SELECT username, secrets, files.name FROM boards_mailbox"
            " JOIN vault ON vault.id = boards_mailbox.account"
            " JOIN accounts ON accounts.id = account_id"
            " JOIN boards_board ON owner = accounts.id JOIN files ON files.id = photo"
        )
    )
    assert set(copied.all()) == {
        ("ana@example.com", b"", "a.png"),
        ("ana@example.com", b"", "b.png"),
    }
    # No row had this id, so it shows the runs of no other row.
    assert await add_row(apps, boards.Card, {"name": "Later"}) == newest + 1
    # The login of the app server can write the rows, and add one.
    app_server = get_app_server_login_name(apps.engine.url.database)
    rights = await apps.execute(
        text(
            "SELECT has_table_privilege(:app_server, 'boards_card', 'INSERT, UPDATE, DELETE'),"
            " has_sequence_privilege(:app_server, 'boards_card_id_seq', 'USAGE'),"
            " has_table_privilege(:app_server, 'boards_card', 'TRUNCATE')"
        ),
        {"app_server": app_server},
    )
    assert rights.one() == (True, True, False)


async def test_the_tables_of_an_app_whose_name_starts_another_name_move_with_their_rows(
    druks_db, apps, boards
):
    core = await druks_db.connection()
    # A table of the app boards_archive, which moved first.
    await apps.execute(text("CREATE TABLE boards_archive_note (id integer)"))

    await bring_tables(core, apps, app_names=("boards", "boards_archive"))

    assert await apps.scalar(text("SELECT count(*) FROM boards_board")) == 2


async def test_a_later_change_keeps_the_old_app_server_only_for_a_column_that_takes_no_value(
    manifests, druks_db, apps, boards
):
    core = await druks_db.connection()
    await bring_tables(core, apps)
    await apps.execute(text("DELETE FROM boards_mailbox"))
    file = BOARDS.replace("{name: due_at, type: time}", "{name: note, type: text}")
    file = file.replace("{name: title, type: text, key: true}", "{name: title, type: text}")
    file += "  - name: Label\n    fields:\n      - {name: name, type: text, key: true}\n"
    await load_records(manifests, druks_db, "boards", file, change_tables=False)
    # A table of core with the name of the new record is no table of this app in web.
    await druks_db.execute(text("CREATE TABLE boards_label (id serial, name varchar)"))
    await druks_db.execute(text("INSERT INTO boards_label (name) VALUES ('of core')"))

    changes = await bring_tables(core, apps)

    kinds = {(change["table"], change["kind"]) for change in changes}
    assert kinds == {
        ("boards_card", "add_empty_column"),
        ("boards_board", "change"),
        ("boards_label", "create_table"),
    }
    # The app moved before, so its new table takes no row of core.
    assert not await apps.scalar(text("SELECT count(*) FROM boards_label"))
    listed = await apps.run_sync(list_table_changes, get_app("boards"))
    assert (listed[0], listed[1]) == ([], [])
    # The second call copies no row again.
    assert not await apps.scalar(text("SELECT count(*) FROM boards_mailbox"))
    assert await apps.scalar(text("SELECT count(*) FROM boards_board")) == 2


async def test_a_move_that_fails_changes_nothing_and_the_next_one_moves_the_rows(
    druks_db, apps, boards, monkeypatch
):
    core = await druks_db.connection()
    copy_linked_rows = table_changes._copy_linked_rows

    async def fail(*args):
        raise ConnectionError

    monkeypatch.setattr(table_changes, "_copy_linked_rows", fail)
    with pytest.raises(ConnectionError):
        async with apps.begin_nested():
            await bring_tables(core, apps)
    names = await apps.run_sync(lambda sync: inspect(sync).get_table_names())
    assert not [name for name in names if name.startswith("boards_")]

    monkeypatch.setattr(table_changes, "_copy_linked_rows", copy_linked_rows)
    async with apps.begin_nested():
        await bring_tables(core, apps)

    assert await read_tables(apps) == await read_tables(core)


async def test_a_table_of_core_that_differs_from_the_file_moves_the_columns_of_both(
    manifests, druks_db, apps, boards
):
    file = BOARDS.replace("{name: due_at, type: time}", "{name: note, type: text}")
    await load_records(manifests, druks_db, "boards", file, change_tables=False)
    core = await druks_db.connection()

    await bring_tables(core, apps)

    cards = await apps.execute(text("SELECT name, note FROM boards_card ORDER BY id"))
    assert cards.all() == [("Same", None), ("Same", None)]
    columns = await core.run_sync(lambda sync: inspect(sync).get_columns("boards_card"))
    # The table of core keeps the column that the file no longer has.
    assert "due_at" in [column["name"] for column in columns]


async def test_an_app_file_with_no_tables_gets_them_in_the_apps_database(
    manifests, declared_services, druks_db, apps
):
    await load_records(manifests, druks_db, "new_boards", BOARDS, change_tables=False)
    core = await druks_db.connection()

    await bring_tables(core, apps, "new_boards")

    assert await apps.run_sync(list_table_changes, get_app("new_boards")) == ([], [], [], [])
    names = await core.run_sync(lambda sync: inspect(sync).get_table_names())
    assert "new_boards_board" not in names


async def test_of_two_moves_at_once_the_second_fails_and_changes_nothing(
    druks_db,
    apps,
    apps_engine,
    boards,
):
    core = await druks_db.connection()
    other_engine = create_async_engine(apps.engine.url, poolclass=NullPool)
    try:
        async with other_engine.connect() as other:
            await bring_tables(core, apps)
            second = asyncio.create_task(bring_tables(core, other))
            # The second one waits for the end of the first one.
            _, waiting = await asyncio.wait([second], timeout=1)
            assert waiting
            await apps.commit()
            with pytest.raises(TableChangeError, match="already exists"):
                await second
        assert await read_tables(apps) == await read_tables(core)
    finally:
        await apps.rollback()
        await other_engine.dispose()
        with apps_engine.begin() as owner:
            for table in (
                "boards_board, boards_card, boards_mailbox",
                "accounts, vault, files",
            ):
                owner.execute(text(f"TRUNCATE {table} CASCADE"))
            owner.execute(text("DROP TABLE boards_board, boards_card, boards_mailbox"))


@pytest.mark.parametrize(
    ("change", "refusal"),
    [
        (
            {
                "app": "boards",
                "table": "accounts",
                "sql": ["ALTER TABLE accounts ADD COLUMN x INT"],
            },
            "the table 'accounts', which is no table of the App file 'boards'",
        ),
        (
            {"app": "chat", "table": "chat_notes", "sql": ["CREATE TABLE chat_notes ( id INT )"]},
            "the table 'chat_notes', which is no table of the App file 'chat'",
        ),
        (
            {"app": "boards", "table": "boards_card", "sql": ["DROP TABLE boards_card"]},
            "that Druks does not run: DROP TABLE boards_card",
        ),
        (
            {
                "app": "boards",
                "table": "boards_card",
                "sql": ["ALTER TABLE boards_card ADD COLUMN x INT; DROP TABLE accounts"],
            },
            "that Druks does not run: ALTER TABLE boards_card ADD COLUMN x INT; DROP",
        ),
        (
            {
                "app": "boards",
                "table": "boards_card",
                "kind": "create_table",
                "sql": ["CREATE TABLE boards_card ( id INT )"],
                "links": [{"sql": "ALTER TABLE accounts ADD COLUMN x INT"}],
            },
            "that Druks does not run: ALTER TABLE accounts ADD COLUMN x INT",
        ),
        # Squawk gets no SQL of a new table, and core makes no backup for an empty column.
        (
            {
                "app": "boards",
                "table": "boards_card",
                "kind": "create_table",
                "sql": ["ALTER TABLE boards_card DROP COLUMN name"],
            },
            "that Druks does not run: ALTER TABLE boards_card DROP COLUMN name",
        ),
        (
            {
                "app": "boards",
                "table": "boards_card",
                "kind": "add_empty_column",
                "sql": ["UPDATE boards_card SET name = ''"],
            },
            "that Druks does not run: UPDATE boards_card SET name = ''",
        ),
        # The table can be an old one when no statement makes it.
        (
            {
                "app": "boards",
                "table": "boards_card",
                "kind": "create_table",
                "sql": [],
                "links": [{"sql": "ALTER TABLE boards_card ADD x INT, DROP COLUMN name"}],
            },
            "the new table 'boards_card' with 0 statements in place of one",
        ),
        (
            {
                "app": "boards",
                "table": "boards_new",
                "kind": "create_table",
                "sql": ["CREATE TABLE boards_new ( id INT ) PARTITION BY LIST (id)"],
                "links": [{"sql": "ALTER TABLE boards_new ATTACH PARTITION boards_card DEFAULT"}],
            },
            "that Druks does not run: ALTER TABLE boards_new ATTACH PARTITION",
        ),
        (
            {
                "app": "boards",
                "table": "boards_card",
                "sql": ["ALTER TABLE boards_card \rDROP COLUMN name"],
            },
            "that Druks does not run: ALTER TABLE boards_card \rDROP COLUMN name",
        ),
        (
            {
                "app": "boards",
                "table": "boards_card",
                "kind": "of_a_newer_app_server",
                "sql": ["ALTER TABLE boards_card ADD COLUMN x INT"],
            },
            "that Druks does not run: ALTER TABLE boards_card ADD COLUMN x INT",
        ),
        # A comment can turn off the rules of Squawk.
        (
            {
                "app": "boards",
                "table": "boards_card",
                "sql": ["ALTER TABLE boards_card /* squawk-ignore-file */ DROP COLUMN name"],
            },
            "that Druks does not run: ALTER TABLE boards_card /* squawk-ignore-file */",
        ),
        (
            {
                "app": "boards",
                "table": "boards_card",
                "sql": ["ALTER TABLE boards_card DROP COLUMN name -- squawk-ignore-file"],
            },
            "that Druks does not run: ALTER TABLE boards_card DROP COLUMN name --",
        ),
    ],
)
def test_core_refuses_a_change_that_is_not_one_statement_on_a_table_of_its_app_file(
    change, refusal
):
    with pytest.raises(TableChangeError) as refused:
        table_changes.check_table_changes([{"kind": "change", **change}], ["boards"], {"boards"})

    assert refusal in str(refused.value)


async def test_the_sql_of_an_app_server_has_only_the_rights_of_the_login_of_the_tables(
    druks_db, apps, boards
):
    core = await druks_db.connection()
    await bring_tables(core, apps)
    login = await core.scalar(text("SELECT current_user"))
    change = {"app": "boards", "table": "boards_card", "kind": "change"}
    # The check of core lets each of these through, and the login of core could do each.
    refused = [
        f"ALTER TABLE boards_card OWNER TO {login}",
        # SQL can leave a role that its session took. The session has no other role to go to.
        "UPDATE boards_card SET name = set_config('role', 'none', true) || pg_read_file('/etc/os')",
    ]

    for statement in refused:
        table_changes.check_table_changes([change | {"sql": [statement]}], ["boards"], {"boards"})
        with pytest.raises(TableChangeError, match="Druks did not change the tables"):
            async with apps.begin_nested():
                await table_changes.apply_table_changes(
                    core, apps, [change | {"sql": [statement]}], {"boards"}
                )

    assert await apps.scalar(text("SELECT session_user")) != login


async def test_squawk_finds_the_risk_of_each_change_but_of_a_new_table_and_an_empty_column():
    changes = [
        {"kind": "create_table", "sql": ["CREATE TABLE boards_label (id SERIAL NOT NULL)"]},
        {"kind": "add_empty_column", "sql": ["ALTER TABLE boards_card ADD COLUMN note VARCHAR"]},
        {
            "kind": "change",
            "sql": [
                "UPDATE boards_card SET name=now()",
                "ALTER TABLE boards_card DROP CONSTRAINT boards_card_name_key",
            ],
        },
        {"kind": "change", "sql": ["ALTER TABLE boards_card ALTER COLUMN name SET NOT NULL"]},
    ]

    _, none_found = await table_changes.examine_with_squawk(changes[:2], [])
    assert not none_found
    _, findings = await table_changes.examine_with_squawk(changes, [])

    assert [finding.rpartition(": ")[0] for finding in findings] == [
        "ALTER TABLE boards_card DROP CONSTRAINT boards_card_name_key: ban-drop-constraint",
        "ALTER TABLE boards_card ALTER COLUMN name SET NOT NULL: adding-not-nullable-field",
    ]


async def test_a_comment_of_a_migration_turns_off_no_rule():
    changes = [{"kind": "change", "sql": ["ALTER TABLE boards_card DROP COLUMN name"]}]
    migration_statements = ["-- squawk-ignore-file\nUPDATE x_y SET z = 1"]

    _, [finding] = await table_changes.examine_with_squawk(changes, migration_statements)

    assert "ban-drop-column" in finding


async def test_a_finding_makes_an_empty_column_a_change_that_core_backs_up():
    changes = [
        {"kind": "add_empty_column", "sql": [f"ALTER TABLE boards_card ADD COLUMN {action}"]}
        for action in ("note VARCHAR", "size FLOAT, DROP COLUMN name")
    ]

    examined, [finding] = await table_changes.examine_with_squawk(changes, [])

    assert "ban-drop-column" in finding
    assert [change["kind"] for change in examined] == ["add_empty_column", "change"]


@pytest.mark.parametrize(
    ("command", "refusal"),
    [
        (("no-such-squawk",), "Squawk, which examines each change of a table, does not start"),
        (("squawk", "--no-such-flag"), "Squawk did not examine the changes of the tables"),
    ],
)
async def test_core_refuses_the_changes_that_squawk_did_not_examine(command, refusal, monkeypatch):
    monkeypatch.setattr(constants, "SQUAWK", command)
    sql = ["ALTER TABLE boards_card ADD COLUMN note VARCHAR"]

    with pytest.raises(TableChangeError, match=refusal):
        await table_changes.examine_with_squawk([{"kind": "add_empty_column", "sql": sql}], [])


async def list_backups(apps) -> list[str]:
    names = await apps.run_sync(
        lambda sync: inspect(sync).get_table_names(schema=constants.BACKUP_SCHEMA)
    )
    return [f"druks_backup.{name}" for name in sorted(names)]


async def test_core_keeps_the_three_newest_backups_of_each_table_that_changes(
    druks_db, apps, boards
):
    core = await druks_db.connection()
    await bring_tables(core, apps)
    # The name of a backup holds only the start of these two names.
    long_names = [f"boards_{'x' * 50}_{end}" for end in ("one", "two")]
    for name in long_names:
        await apps.execute(text(f"CREATE TABLE {name} (name varchar)"))
    changes = [
        {"table": table, "kind": "change", "sql": [f"UPDATE {table} SET name = name || '!'"]}
        for table in ("boards_card", *long_names)
    ]

    made = [
        await table_changes.apply_table_changes(core, apps, changes, {"boards"}) for _ in range(4)
    ]

    assert await list_backups(apps) == sorted(backup for backups in made[1:] for backup in backups)
    # The oldest backup that stays has the rows of after the first change.
    names = await apps.scalars(text(f"SELECT name FROM {made[1][0]}"))
    assert names.all() == ["Same!", "Same!"]

    empty_column = ["ALTER TABLE boards_card ADD COLUMN note VARCHAR"]
    added = [{"table": "boards_card", "kind": "add_empty_column", "sql": empty_column}]
    assert not await table_changes.apply_table_changes(core, apps, added, {"boards"})


async def test_changes_that_fail_leave_no_backup(druks_db, apps, boards):
    core = await druks_db.connection()
    await bring_tables(core, apps)
    unique = ["ALTER TABLE boards_card ADD UNIQUE (name)"]

    with pytest.raises(TableChangeError, match="could not create unique index"):
        async with apps.begin_nested():
            await table_changes.apply_table_changes(
                core, apps, [{"table": "boards_card", "kind": "change", "sql": unique}], {"boards"}
            )

    assert not await list_backups(apps)


async def test_a_migration_backs_up_no_table_of_a_turned_off_app(apps, monkeypatch):
    load_app("field_notes")
    monkeypatch.setattr(table_sql, "list_disabled_apps", lambda: {"field_notes_archive"})
    for table in ("field_notes_note", "field_notes_archive_note"):
        await apps.execute(text(f"CREATE TABLE {table} (id integer)"))

    listed = await apps.run_sync(table_sql.list_python_app_migrations, ["field_notes"], {})

    assert [migration["tables"] for migration in listed["migrations"]] == [["field_notes_note"]]


async def test_the_app_server_writes_migrations_with_no_settings_in_its_environment(
    apps, monkeypatch
):
    load_app("field_notes")
    monkeypatch.setattr(alembic_support, "load_settings", None)

    listed = await apps.run_sync(
        table_sql.list_python_app_migrations, ["field_notes"], {"field_notes": "field_notes_0002"}
    )

    assert not listed["refusals"]
    [migration] = listed["migrations"]
    assert any("CREATE TABLE field_notes_note" in sql for sql in migration["new"])
    assert [sql.split(" SET ")[0] for sql in migration["changes"]] == [
        "ALTER TABLE field_notes_note ADD COLUMN written_by VARCHAR",
        "UPDATE alembic_version_field_notes",
    ]


@pytest.mark.parametrize("table", ["accounts_copy", "field_notes_note", "notes_more_page"])
async def test_a_migration_copies_no_table_of_core_that_is_not_its_own(druks_db, apps, table):
    load_app("field_notes")
    core = await druks_db.connection()
    # The app of a migration can take the name of an app that web runs.
    app = "field_notes" if table == "field_notes_note" else "notes"
    if app == "notes":
        await core.execute(text(f"CREATE TABLE {table} (id integer)"))
    new = [
        f"CREATE TABLE alembic_version_{app} (version_num varchar)",
        f"CREATE TABLE {table} (id integer)",
    ]
    migration = {"app": app, "new": new, "changes": [], "tables": [], "encrypted": []}

    with pytest.raises(TableChangeError, match=f"make the table '{table}'"):
        await table_changes.apply_migrations(
            core, apps, [migration], "", {app}, {"field_notes", "notes", "notes_more"}
        )


async def test_an_install_moves_an_app_one_time_and_no_app_that_is_turned_off(apps, monkeypatch):
    monkeypatch.setattr(table_changes, "list_disabled_apps", lambda: {"notes_off"})
    await apps.execute(text("CREATE TABLE alembic_version_notes_old (version_num varchar)"))
    in_core = dict.fromkeys(("notes_new", "notes_old", "notes_off"), "0001")

    assert await table_changes.list_apps_to_move(apps, in_core) == {"notes_new"}


@pytest.mark.parametrize(("app", "table"), [("agent", "agent_calls"), ("notes", "notes_more_page")])
def test_the_app_server_makes_no_table_of_druks_or_of_another_app(app, table):
    change = {
        "app": app,
        "table": table,
        "kind": "create_table",
        "sql": [f"CREATE TABLE {table} (id INTEGER)"],
    }

    with pytest.raises(TableChangeError, match=f"asks for a change of the table '{table}'"):
        table_changes.check_table_changes([change], [app], {"agent", "notes", "notes_more"})
