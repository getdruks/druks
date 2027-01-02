"""The Inbox reads the rows of App files with SQL that it makes from the records of the
catalog. The page of a row reads them with the table class. Both must show the same row."""

from zoneinfo import ZoneInfo

from druks.accounts.models import Account
from druks.catalog import Catalog
from druks.inbox.reads import get_waiting_counts
from druks.inbox.rows import AppFileRows
from druks.manifests.reads import AppReads
from druks.registry import get_app
from druks.secrets.models import VaultSecret
from sqlalchemy import select
from test_manifest_apps import MAILBOXES, add_row, load_mailboxes, load_records, seed_question

# A shelf has no list page, so its crates show under the site. A crate has a number for a
# key, a label has no title, and a log line has neither.
DEPOT = """
navigation: [Site]
records:
  - name: Site
    fields:
      - {name: code, type: slug, key: true}
      - {name: shelves, type: Shelf, many: true}
      - {name: crates, type: Crate, many: true}
      - {name: note, type: text, editable: true}
  - name: Shelf
    fields:
      - {name: place, type: text, key: true}
      - {name: heading, title: true}
      - {name: crates, type: Crate, many: true}
      - {name: note, type: text, editable: true}
  - name: Crate
    fields:
      - {name: number, type: number, key: true}
      - {name: note, type: text, editable: true}
  - name: LogLine
    fields:
      - {name: note, type: text, editable: true}
workflows:
  - name: open_crate
    record: Crate
    steps: [{name: open, run: "true"}]
"""


async def read_rows(session, name, account) -> AppFileRows:
    catalog = await Catalog.current(session)
    return AppFileRows(catalog.apps[name], catalog, account)


async def add_depot(manifests, session, name):
    """The module of the App file, and the rows of a site with a shelf and two crates."""
    module = await load_records(manifests, session, name, DEPOT)
    site = await add_row(session, module.Site, {"code": "north"})
    shelf = await add_row(session, module.Shelf, {"place": "left", "_site_id": site})
    titled = await add_row(
        session, module.Shelf, {"place": "right", "heading": "Cold", "_site_id": site}
    )
    rows = [(module.Site, site), (module.Shelf, shelf), (module.Shelf, titled)]
    for number, owner in ((12, {"_shelf_id": titled}), (1.5, {"_site_id": site}), (7, {})):
        rows.append(
            (module.Crate, await add_row(session, module.Crate, {"number": number} | owner))
        )
    rows.append((module.LogLine, await add_row(session, module.LogLine, {"note": "Opened."})))
    return module, [await session.get(model, row_id) for model, row_id in rows]


async def test_a_row_shows_the_title_and_the_parents_that_its_page_shows(
    manifests, declared_services, druks_db
):
    _, rows = await add_depot(manifests, druks_db, "depot_titles")
    account = await Account.get_or_create(druks_db, "op@example.com")
    zone = ZoneInfo(Account.get_local_timezone(account))
    reads = AppReads(druks_db, get_app("depot_titles"), account)
    app_file = await read_rows(druks_db, "depot_titles", account)
    identities = [("depot_titles", row.subject_type, str(row.id)) for row in rows]

    found = await app_file.list_by_identity(druks_db, identities)

    titles = []
    for row, identity in zip(rows, identities, strict=True):
        title = await app_file.get_title(druks_db, *found[identity])
        parents = await app_file.list_parent_links(druks_db, *found[identity])
        assert title == row.get_title(zone)
        assert parents == await reads.list_parent_links(row)
        titles.append((title, [link.label for link in parents]))
    assert titles == [
        ("north", ["Sites"]),
        ("Untitled Shelf", ["Sites", "north"]),
        ("Cold", ["Sites", "north"]),
        ("12", ["Sites", "north", "Cold"]),
        ("1.5", ["Sites", "north"]),
        ("7", []),
        ("Opened.", []),
    ]


async def test_each_waiting_row_counts_once_on_the_list_that_shows_it(
    manifests, declared_services, druks_db
):
    _, rows = await add_depot(manifests, druks_db, "depot_counts")
    account = await Account.get_or_create(druks_db, "op@example.com")
    for row in rows[3:6]:
        await seed_question(druks_db, "depot_counts.open_crate", row, account)

    counts = await get_waiting_counts(druks_db, account)

    # Two crates show under the site, and no list shows the third.
    assert counts.by_page == {"/depot_counts/site": 2, "/depot_counts": 1}
    assert counts.by_app == {"depot_counts": 3}


async def test_only_the_owner_finds_a_row_with_a_sign_in(manifests, declared_services, druks_db):
    ana, bo = await load_mailboxes(manifests, druks_db, "mail_rows")
    module = await load_records(manifests, druks_db, "mail_rows", MAILBOXES)
    [sign_in] = await druks_db.scalars(select(VaultSecret).where(VaultSecret.account_id == ana.id))
    row_id = await add_row(druks_db, module.Mailbox, {"account": sign_in.id})
    row = await druks_db.get(module.Mailbox, row_id)
    await seed_question(druks_db, "mail_rows.sort_mail", row, ana)
    catalog = await Catalog.current(druks_db)
    identity = ("mail_rows", "mailbox", str(row_id))
    zone = ZoneInfo(Account.get_local_timezone(ana))

    for account, title in ((ana, "Ana@Example.com"), (bo, None)):
        app_file = AppFileRows(catalog.apps["mail_rows"], catalog, account)
        found = await app_file.list_by_identity(druks_db, [identity])
        assert bool(found) is bool(title)
        if title:
            assert (
                await app_file.get_title(druks_db, *found[identity]) == title == row.get_title(zone)
            )
