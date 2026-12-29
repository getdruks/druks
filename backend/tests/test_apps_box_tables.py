"""The move of the tables of an App file from the core database to the apps database."""

# A test takes a fixture of test_apps_box as a parameter of the same name.
# ruff: noqa: F811

import asyncio

import pytest
import pytest_asyncio
from druks.accounts.models import Account
from druks.apps_box import tables
from druks.apps_box.tables import bring_file_tables
from druks.files import File
from druks.manifests.exceptions import TableMismatchError
from druks.manifests.tables import list_table_changes
from druks.registry import get_app
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from sqlalchemy import NullPool, delete, inspect, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.schema import CreateTable
from test_apps_box import apps_engine  # noqa: F401 -- a fixture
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
    """A connection to the apps database, whose transaction ends with the test."""
    engine = create_async_engine(apps_engine.url, poolclass=NullPool)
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
    monkeypatch.setattr(tables, "_IDS_IN_ONE_READ", 1)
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


async def test_the_tables_of_an_app_file_move_with_their_rows(druks_db, apps, boards):
    core = await druks_db.connection()
    card = boards.Card.__table__
    newest = await add_row(druks_db, boards.Card, {"name": "Newest"})
    await druks_db.execute(delete(card).where(card.c.id == newest))
    before = await read_tables(core)

    await bring_file_tables(core, apps, get_app("boards"))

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
    # The process can make the table again, with its links.
    assert "FOREIGN KEY" in str(CreateTable(boards.Mailbox.__table__))


async def test_a_later_call_changes_the_tables_and_copies_nothing(
    manifests, druks_db, apps, boards
):
    core = await druks_db.connection()
    await bring_file_tables(core, apps, get_app("boards"))
    await apps.execute(text("DELETE FROM boards_mailbox"))
    file = BOARDS.replace("{name: due_at, type: time}", "{name: note, type: text}")
    await load_records(manifests, druks_db, "boards", file, change_tables=False)

    await bring_file_tables(core, apps, get_app("boards"))

    changes = await apps.run_sync(list_table_changes, get_app("boards"))
    assert (changes[0], changes[1]) == ([], [])
    assert not await apps.scalar(text("SELECT count(*) FROM boards_mailbox"))
    assert await apps.scalar(text("SELECT count(*) FROM boards_board")) == 2


async def test_a_move_that_fails_changes_nothing_and_the_next_one_moves_the_rows(
    druks_db, apps, boards, monkeypatch
):
    core = await druks_db.connection()
    continue_ids = tables._continue_ids

    async def fail(*args):
        raise ConnectionError

    monkeypatch.setattr(tables, "_continue_ids", fail)
    with pytest.raises(ConnectionError):
        async with apps.begin_nested():
            await bring_file_tables(core, apps, get_app("boards"))
    names = await apps.run_sync(lambda sync: inspect(sync).get_table_names())
    assert not [name for name in names if name.startswith("boards_")]
    assert not await apps.scalar(text("SELECT count(*) FROM files"))

    monkeypatch.setattr(tables, "_continue_ids", continue_ids)
    async with apps.begin_nested():
        await bring_file_tables(core, apps, get_app("boards"))

    assert await read_tables(apps) == await read_tables(core)


async def test_tables_that_do_not_match_the_file_do_not_move(manifests, druks_db, apps, boards):
    file = BOARDS.replace("{name: due_at, type: time}", "{name: note, type: text}")
    await load_records(manifests, druks_db, "boards", file, change_tables=False)

    with pytest.raises(TableMismatchError) as refused:
        await bring_file_tables(await druks_db.connection(), apps, get_app("boards"))

    assert str(refused.value) == (
        "Druks did not move the tables of the App file 'boards' to the apps database, because "
        "they do not match the file. `druks init-db` would add the column 'note' to the table "
        "'boards_card'. Run `druks init-db`, then move the tables again."
    )
    names = await apps.run_sync(lambda sync: inspect(sync).get_table_names())
    assert not [name for name in names if name.startswith("boards_")]


async def test_an_app_file_with_no_tables_gets_them_in_the_apps_database(
    manifests, declared_services, druks_db, apps
):
    await load_records(manifests, druks_db, "new_boards", BOARDS, change_tables=False)
    core = await druks_db.connection()

    await bring_file_tables(core, apps, get_app("new_boards"))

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
    other_engine = create_async_engine(apps_engine.url, poolclass=NullPool)
    try:
        async with other_engine.connect() as other:
            await bring_file_tables(core, apps, get_app("boards"))
            second = asyncio.create_task(bring_file_tables(core, other, get_app("boards")))
            # The second one waits for the end of the first one.
            _, waiting = await asyncio.wait([second], timeout=1)
            assert waiting
            await apps.commit()
            with pytest.raises(IntegrityError, match="already exists"):
                await second
        assert await read_tables(apps) == await read_tables(core)
    finally:
        await apps.rollback()
        for table in ("boards_board, boards_card, boards_mailbox", "accounts, vault, files"):
            await apps.execute(text(f"TRUNCATE {table} CASCADE"))
        await apps.execute(text("DROP TABLE boards_board, boards_card, boards_mailbox"))
        await apps.commit()
        await other_engine.dispose()
