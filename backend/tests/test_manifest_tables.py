from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
import yaml
from conftest import hide_row, record_queries
from druks import ui
from druks.accounts.models import Account
from druks.catalog import Catalog
from druks.manifests import cells, spec
from druks.manifests.check import check_manifests
from druks.manifests.exceptions import ManifestError
from druks.registry import get_app
from druks.testing import asgi_client, seed_run
from test_manifest_apps import (
    APP_FILE,
    add_row,
    blocks_of,
    call_as,
    load_records,
    mount_app_files,
    read_cells,
    read_row_form,
    read_table,
    seed_question,
    store_file,
)
from test_manifest_counts import COUNTED_ITEMS
from test_manifest_row_status import LEADS_AND_REPLIES, add_lead, add_reply, read_state

LEADS_AND_CONTACTS = """
records:
  - name: Lead
    columns:
      - field: company
        label: Customer
        description: "{{ record.stage }} · Calls {{ record.calls }}"
      - contacts
      - contacts.called_at
    fields:
      - {name: code, type: text, key: true}
      - {name: company, title: true}
      - {name: logo, type: file, image: true}
      - {name: stage, choices: [new, answered], editable: true}
      - {name: follow_up_at, type: time}
      - {name: contacts, type: Contact, many: true}
      - {name: calls, type: number, count: contacts}
  - name: Contact
    fields:
      - {name: name, type: text, key: true, editable: true}
      - {name: lead, type: Lead}
      - {name: photo, type: file, image: true}
      - {name: called_at, type: time, label: Call time}
navigation: [Lead, Contact]
workflows:
  - name: follow_up
    record: Lead
    steps:
      - {name: read, run: "true"}
"""

CALLS = """
navigation: [Lead, calls_by_lead, Call]
views:
  - name: calls_by_lead
    label: Calls by lead
    description: Each call, under its lead.
    table: {rows: Call, group: lead, sort: [-minutes]}
fields:
  - {name: calls, type: number, count: Call}
metrics: [calls]
records:
  - name: Lead
    fields:
      - {name: code, type: text, key: true}
      - {name: company, title: true, editable: true}
  - name: Call
    columns: [code, {field: minutes, label: Length}]
    fields:
      - {name: code, type: text, key: true}
      - {name: lead, type: Lead}
      - {name: minutes, type: number}
workflows:
  - name: review
    record: Call
    steps:
      - {name: read, run: "true"}
"""


async def test_navigation_places_the_view_between_the_lists(manifests, declared_services, druks_db):
    """The column uses the label and address of the view at its place in navigation."""
    await load_records(manifests, druks_db, "desk_column", CALLS)

    pages = get_app("desk_column").navigation_pages()

    assert [(page.route, page.label) for page in pages] == [
        ("/", "Overview"),
        ("/lead", "Leads"),
        ("/calls_by_lead", "Calls by lead"),
        ("/call", "Calls"),
    ]


async def test_an_app_view_shows_the_numbers_of_the_app_and_the_columns_of_the_record(
    manifests, declared_services, druks_db
):
    """The view has its own heading and a link to the row. Its add action matches the list."""
    records = await load_records(manifests, druks_db, "desk_view", CALLS)
    call = await add_row(druks_db, records.Call, {"code": "First", "minutes": 5})

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/desk_view/pages/calls_by_lead")).json()

    assert (page["title"], page["description"]) == ("Calls by lead", "Each call, under its lead.")
    assert page["listPlural"] == "Calls"
    assert page["controls"][0]["operation"] == "add_call"
    metrics, section = page["blocks"]
    [metric] = metrics["metrics"]
    assert (metric["label"], metric["value"]["number"]) == ("Calls", 1)
    assert not section["title"]
    [table] = section["blocks"]
    assert [column["label"] for column in table["columns"]] == ["Code", "Length"]
    assert read_cells(table) == [[("First", str(call)), 5]]


async def test_an_app_view_without_a_label_takes_it_from_its_name(
    manifests, declared_services, druks_db
):
    """The page has no line under its title when the file gives no description."""
    app_file = CALLS.replace("    label: Calls by lead\n", "").replace(
        "    description: Each call, under its lead.\n", ""
    )
    await load_records(manifests, druks_db, "short_view", app_file)

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/short_view/pages/calls_by_lead")).json()

    assert (page["title"], page["description"]) == ("Calls by lead", "")
    labels = [route.label for route in get_app("short_view").navigation_pages()]
    assert labels == ["Overview", "Leads", "Calls by lead", "Calls"]


async def test_an_app_view_orders_rows_without_pages_by_a_count(
    manifests, declared_services, druks_db
):
    """The items with the most estimates come first."""
    tracker = COUNTED_ITEMS.replace(
        "  - name: Item\n    fields:",
        """  - name: Item
    columns: [code, estimate_count]
    fields:
      - {name: estimate_count, type: number, count: estimates}""",
    )
    tracker += """
navigation: [Product, by_estimates]
views:
  - name: by_estimates
    label: Estimates
    description: Items with the most estimates first.
    table: {rows: Item, sort: [-estimate_count]}
"""
    records = await load_records(manifests, druks_db, "item_estimates", tracker)
    product = await add_row(druks_db, records.Product, {"name": "Desk"})
    for code, count in [("A", 0), ("B", 2), ("C", 1)]:
        item = await add_row(druks_db, records.Item, {"_product_id": product, "code": code})
        for day in range(count):
            await add_row(druks_db, records.Estimate, {"_item_id": item, "day": str(day)})

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/item_estimates/pages/by_estimates")).json()

    _, rows = read_table(page, "item")
    assert rows == [["B", 2], ["C", 1], ["A", 0]]


async def test_calls_group_by_lead_title_then_sort_by_minutes(
    manifests, declared_services, druks_db
):
    """Each heading opens its lead. Calls without a lead come last."""
    records = await load_records(manifests, druks_db, "call_groups", CALLS)
    zed = await add_row(druks_db, records.Lead, {"code": "Zed"})
    apex = await add_row(druks_db, records.Lead, {"code": "Zulu", "company": "Apex"})
    other = await add_row(druks_db, records.Lead, {"code": "Bravo", "company": "Apex"})
    for lead, minutes in [(apex, 2), (zed, 6), (other, 3), (apex, 4), (None, 8)]:
        await add_row(
            druks_db, records.Call, {"code": str(minutes), "lead": lead, "minutes": minutes}
        )

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/call_groups/pages/calls_by_lead")).json()

    _, section = page["blocks"]
    [table] = section["blocks"]
    assert [row["cells"][1]["number"] for row in table["rows"]] == [4, 2, 3, 6, 8]
    *groups, missing = [row["group"] for row in table["rows"]]
    assert [(head["text"], head["link"]["subject"]) for head in groups] == [
        ("Apex", {"subjectApp": "call_groups", "subjectType": "lead", "subjectId": str(apex)}),
        ("Apex", {"subjectApp": "call_groups", "subjectType": "lead", "subjectId": str(apex)}),
        ("Apex", {"subjectApp": "call_groups", "subjectType": "lead", "subjectId": str(other)}),
        (
            "Untitled Lead",
            {"subjectApp": "call_groups", "subjectType": "lead", "subjectId": str(zed)},
        ),
    ]
    assert missing == "No Lead"


async def test_a_view_shows_only_visible_calls_and_lead_titles(
    manifests, declared_services, druks_db, monkeypatch
):
    """A hidden lead gives no heading. A hidden call gives no row or count."""
    records = await load_records(manifests, druks_db, "call_access", CALLS)
    lead = await add_row(druks_db, records.Lead, {"code": "Private"})
    visible = await add_row(druks_db, records.Call, {"code": "Open", "lead": lead})
    hidden = await add_row(druks_db, records.Call, {"code": "Closed"})
    hide_row(monkeypatch, records.Call, hidden)
    hide_row(monkeypatch, records.Lead, lead)

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/call_access/pages/calls_by_lead")).json()

    metrics, section = page["blocks"]
    assert metrics["metrics"][0]["value"]["number"] == 1
    [row] = section["blocks"][0]["rows"]
    assert row["cells"][0]["link"]["subject"]["subjectId"] == str(visible)
    assert row["group"] == "No Lead"


async def test_a_record_groups_by_link_without_app_views(manifests, declared_services, druks_db):
    """The record table can group by lead with the same pages and column."""
    app_file = LEADS_AND_CONTACTS.replace(
        "  - name: Contact\n", "  - name: Contact\n    views: [{table: {group: lead}}]\n"
    )
    records = await load_records(manifests, druks_db, "contact_groups", app_file)
    lead = await add_row(druks_db, records.Lead, {"code": "Shop"})
    await add_row(druks_db, records.Contact, {"name": "Ana", "_lead_id": lead, "lead": lead})

    app = get_app("contact_groups")
    assert [page.route for page in app.navigation_pages()] == ["/", "/lead", "/contact"]
    assert {page.route for page in app.pages()} == {
        "/",
        "/lead",
        "/lead/add",
        "/lead/{row_id}",
        "/lead/{row_id}/contacts",
        "/contact",
        "/contact/{row_id}",
    }
    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/contact_groups/pages/contact")).json()

    [row] = page["blocks"][0]["blocks"][0]["rows"]
    assert row["group"]["link"]["subject"]["subjectType"] == "lead"
    assert len(row["cells"]) == 2
    assert row["group"]["text"] == "Untitled Lead"


GROUPED_LEADS = LEADS_AND_REPLIES.replace(
    "  - name: Lead",
    "  - name: Lead\n    views: [{table: {group: status, sort: [company]}}]",
).replace("[New, Won]", "[Won, New]")


async def get_lead_table(client, name):
    page = (await client.get(f"/api/apps/{name}/pages/lead")).json()
    return page["blocks"][0]["blocks"][0]


async def test_status_groups_put_work_before_choices_then_other_words_in_order(
    manifests, declared_services, druks_db
):
    """The list uses the state of each lead even without a status column."""
    app_file = GROUPED_LEADS.replace("    views:", "    columns: [company]\n    views:")
    records = await load_records(manifests, druks_db, "by_status", app_file)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    for company, stage in [
        ("Acme", "New"),
        ("Beta", "Trial"),
        ("Cove", "Won"),
        ("Dune", "Won"),
        ("Bay", "Won"),
        ("Echo", "Cold"),
    ]:
        await add_row(druks_db, records.Lead, {"company": company, "stage": stage})
    for company, state in [("Fox", "running"), ("Hill", "failed"), ("Lake", "parked")]:
        lead_id = await add_row(druks_db, records.Lead, {"company": company, "stage": "New"})
        lead = await druks_db.get(records.Lead, lead_id)
        if state == "parked":
            await seed_question(druks_db, "by_status.follow_up", lead, ana)
        else:
            await seed_run(druks_db, kind="by_status.follow_up", subject=lead, state=state)

    async with call_as(ana) as client:
        table = await get_lead_table(client, "by_status")

    assert [(row["group"], row["cells"][0]["text"]) for row in table["rows"]] == [
        ("Needs you", "Lake"),
        ("Failed", "Hill"),
        ("Working", "Fox"),
        ("Won", "Bay"),
        ("Won", "Cove"),
        ("Won", "Dune"),
        ("New", "Acme"),
        ("Cold", "Echo"),
        ("Trial", "Beta"),
    ]


async def test_needs_you_obeys_an_explicit_sort(manifests, declared_services, druks_db):
    """Within a group, an explicit sort takes precedence over waiting time."""
    records = await load_records(manifests, druks_db, "by_wait", GROUPED_LEADS)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    for company, hour in [("Beta", 11), ("Zed", 9), ("Acme", 10)]:
        lead_id = await add_row(druks_db, records.Lead, {"company": company})
        lead = await druks_db.get(records.Lead, lead_id)
        question = await seed_question(druks_db, "by_wait.follow_up", lead, ana)
        question.input_requested_at = datetime(2026, 1, 1, hour, tzinfo=UTC)
    await druks_db.flush()

    async with call_as(ana) as client:
        table = await get_lead_table(client, "by_wait")

    assert [(row["group"], row["cells"][0]["text"]) for row in table["rows"]] == [
        ("Needs you", "Acme"),
        ("Needs you", "Beta"),
        ("Needs you", "Zed"),
    ]


async def test_a_lead_stays_under_its_own_word_when_a_reply_waits(
    manifests, declared_services, druks_db
):
    """The line under the name of the lead says that the reply waits."""
    records, lead = await add_lead(manifests, druks_db, "reply_group", GROUPED_LEADS)
    reply = await add_reply(druks_db, records, lead)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    await seed_question(druks_db, "reply_group.review_reply", reply, ana)
    async with call_as(ana) as client:
        table = await get_lead_table(client, "reply_group")

    [row] = table["rows"]
    assert (row["group"], row["cells"][0]["related"][0]["label"]) == ("Won", "“Quote” needs you")


async def test_leads_with_no_status_come_last(manifests, declared_services, druks_db):
    """A lead with no word follows the words of a field without choices."""
    app_file = GROUPED_LEADS.replace("choices: [Won, New]", "type: text")
    records = await load_records(manifests, druks_db, "empty_status", app_file)
    await add_row(druks_db, records.Lead, {"company": "Acme"})
    await add_row(druks_db, records.Lead, {"company": "Beta", "stage": "Won"})
    await add_row(druks_db, records.Lead, {"company": "Cove", "stage": "New"})

    async with asgi_client(mount_app_files()) as client:
        table = await get_lead_table(client, "empty_status")

    assert [row["group"] for row in table["rows"]] == ["New", "Won", "Other Leads"]


async def test_finished_work_is_no_group_of_a_list_by_status(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "done_status", GROUPED_LEADS)
    for company, stage in [("Acme", None), ("Beta", "Won")]:
        lead_id = await add_row(druks_db, records.Lead, {"company": company, "stage": stage})
        lead = await druks_db.get(records.Lead, lead_id)
        await seed_run(druks_db, kind="done_status.follow_up", subject=lead, state="finished")

    async with asgi_client(mount_app_files()) as client:
        table = await get_lead_table(client, "done_status")

    assert [row["group"] for row in table["rows"]] == ["Won", "Other Leads"]
    assert "groupState" not in table["rows"][1]["cells"][0]


@pytest.mark.parametrize(
    ("group", "line"), [("Failed", "No address for {}."), ("Won", "“{}” failed")]
)
async def test_status_groups_use_the_same_number_of_queries_for_one_lead_and_many(
    manifests, declared_services, druks_db, group, line
):
    """A read gets in batches the state of the leads, for the groups and for the lines of
    the failures, and the replies that failed."""
    name = f"group_reads_{group.lower()}"
    records = await load_records(manifests, druks_db, name, GROUPED_LEADS)
    counts = []
    # A transaction asks once which release is current.
    await Catalog.current(druks_db)
    async with asgi_client(mount_app_files()) as client:
        for companies in (["Acme"], ["Beta", "Cove", "Dune"]):
            for company in companies:
                values = {"company": company, "stage": "Won"}
                lead_id = await add_row(druks_db, records.Lead, values)
                failed = await druks_db.get(records.Lead, lead_id)
                kind = f"{name}.follow_up"
                if group == "Won":
                    failed = await add_reply(druks_db, records, failed, company)
                    kind = f"{name}.review_reply"
                await seed_run(
                    druks_db,
                    kind=kind,
                    subject=failed,
                    state="failed",
                    failure=f"No address for {company}.",
                )
            async with record_queries(druks_db) as queries:
                table = await get_lead_table(client, name)
            counts.append(len(queries))

    assert [
        (
            row["group"],
            cell["work"]["failure"] if group == "Failed" else cell["related"][0]["label"],
        )
        for row in table["rows"]
        for cell in row["cells"][:1]
    ] == [(group, line.format(company)) for company in ("Acme", "Beta", "Cove", "Dune")]
    assert 0 < counts[0] == counts[1]


async def test_groups_follow_the_choices_and_keep_priority_inside_each_group(
    manifests, declared_services, druks_db
):
    app_file = LEADS_AND_CONTACTS.replace(
        "    columns:", "    views: [{table: {group: stage}}]\n    columns:"
    )
    records = await load_records(manifests, druks_db, "by_stage", app_file)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    first = await add_row(
        druks_db, records.Lead, {"code": "first", "company": "first", "stage": "new"}
    )
    await seed_question(
        druks_db, "by_stage.follow_up", await druks_db.get(records.Lead, first), ana
    )
    await add_row(druks_db, records.Lead, {"code": "second", "company": "second", "stage": "new"})
    await add_row(druks_db, records.Lead, {"code": "last", "company": "last", "stage": "answered"})

    async with call_as(ana) as client:
        table = await get_lead_table(client, "by_stage")

    assert [(row["group"], row["cells"][0]["text"]) for row in table["rows"]] == [
        ("New", "first"),
        ("New", "second"),
        ("Answered", "last"),
    ]


@pytest.mark.parametrize("is_descending", [False, True])
async def test_local_days_have_relative_headings_and_no_time_comes_last(
    manifests, declared_services, druks_db, is_descending
):
    order = "-follow_up_at" if is_descending else "follow_up_at"
    app_file = LEADS_AND_CONTACTS.replace(
        "    columns:",
        f"    views: [{{table: {{group: follow_up_at, sort: [{order}]}}}}]\n    columns:",
    )
    app = "newest_day" if is_descending else "oldest_day"
    records = await load_records(manifests, druks_db, app, app_file)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    ana.timezone = "Asia/Tokyo"
    today = datetime.now(ZoneInfo(ana.timezone)).replace(hour=1, minute=0)
    headings = []
    for offset, prefix in [(-1, "Yesterday"), (0, "Today"), (1, "Tomorrow")]:
        local_time = today + timedelta(days=offset)
        year = f" {local_time.year}" if local_time.year != today.year else ""
        headings.append(f"{prefix} · {local_time:%a %-d %b}{year}")
        await add_row(
            druks_db, records.Lead, {"code": prefix, "follow_up_at": local_time.astimezone(UTC)}
        )
    await add_row(druks_db, records.Lead, {"code": "later"})

    async with call_as(ana) as client:
        table = await get_lead_table(client, app)

    if is_descending:
        headings.reverse()
    assert [row["group"] for row in table["rows"]] == [*headings, "No Follow up at"]


async def test_sort_by_a_stored_field_keeps_question_priority(
    manifests, declared_services, druks_db
):
    app_file = LEADS_AND_CONTACTS.replace(
        "    columns:", "    views: [{table: {group: stage, sort: [-company]}}]\n    columns:"
    )
    records = await load_records(manifests, druks_db, "by_company", app_file)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    for company in ["Zed", "Apex"]:
        lead = await add_row(
            druks_db, records.Lead, {"code": company, "company": company, "stage": "new"}
        )
    await seed_question(
        druks_db, "by_company.follow_up", await druks_db.get(records.Lead, lead), ana
    )

    async with call_as(ana) as client:
        table = await get_lead_table(client, "by_company")

    assert [row["cells"][0]["text"] for row in table["rows"]] == ["Apex", "Zed"]


async def test_sort_by_a_count_then_a_name(manifests, declared_services, druks_db):
    tracker = COUNTED_ITEMS.replace(
        "    columns:", "    views: [{table: {sort: [-items, name]}}]\n    columns:"
    )
    records = await load_records(manifests, druks_db, "by_size", tracker)
    for name in ("Beta", "Alpha", "Absent"):
        product = await add_row(druks_db, records.Product, {"name": name})
        if name != "Absent":
            await add_row(druks_db, records.Item, {"_product_id": product, "code": "A"})

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/by_size/pages/product")).json()

    _, rows = read_table(page, "product")
    assert [row[0][0] for row in rows] == ["Alpha", "Beta", "Absent"]


@pytest.mark.parametrize(
    ("group", "expected"),
    [
        ("", "Wed 30 Dec 2020, 09:00 and Wed 30 Dec 2020, 12:00"),
        ("follow_up_at", "09:00 and 12:00"),
    ],
)
async def test_a_path_orders_distinct_local_times_and_omits_the_group_day(
    manifests, declared_services, druks_db, group, expected
):
    app_file = LEADS_AND_CONTACTS
    if group:
        app_file = app_file.replace(
            "    columns:", "    views: [{table: {group: follow_up_at}}]\n    columns:"
        )
    app = "call_hours" if group else "call_dates"
    records = await load_records(manifests, druks_db, app, app_file)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    ana.timezone = "Asia/Tokyo"
    day = datetime(2020, 12, 30, tzinfo=UTC)
    lead = await add_row(druks_db, records.Lead, {"code": "acme", "follow_up_at": day})
    for name, hour in [("A", 3), ("B", 0), ("C", 3)]:
        await add_row(
            druks_db,
            records.Contact,
            {"_lead_id": lead, "name": name, "called_at": day.replace(hour=hour)},
        )

    async with call_as(ana) as client:
        table = await get_lead_table(client, app)

    assert table["columns"][2]["label"] == "Contact Call time"
    assert table["rows"][0]["cells"][2]["text"] == expected


async def test_a_list_without_a_sort_starts_with_the_latest_change(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "lead_changes", LEADS_AND_CONTACTS)
    now = datetime.now(UTC)
    for company, days in [("Acme", 2), ("Beta", 1)]:
        changed = now - timedelta(days=days)
        await add_row(
            druks_db,
            records.Lead,
            {"code": company, "company": company, "follow_up_at": changed, "updated_at": changed},
        )

    async with asgi_client(mount_app_files()) as client:
        table = await get_lead_table(client, "lead_changes")

    assert [row["cells"][0]["text"] for row in table["rows"]] == ["Beta", "Acme"]


async def test_a_time_is_its_day_and_hour_in_a_list_and_in_details(
    manifests, declared_services, druks_db
):
    """Ana reads a time in her timezone, and the hour alone under its day."""
    app_file = LEADS_AND_CONTACTS.replace(
        "navigation: [Lead, Contact]",
        """navigation: [Lead, Contact, by_day]
views:
  - name: by_day
    table: {rows: Contact, group: called_at}""",
    )
    records = await load_records(manifests, druks_db, "call_times", app_file)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    ana.timezone = "Asia/Tokyo"
    call = {"name": "Bo", "called_at": datetime(2026, 12, 17, tzinfo=UTC)}
    contact = await add_row(druks_db, records.Contact, call)

    async with call_as(ana) as client:
        listing = (await client.get("/api/apps/call_times/pages/contact")).json()
        by_day = (await client.get("/api/apps/call_times/pages/by_day")).json()
        page = (await client.get(f"/api/apps/call_times/pages/contact/{contact}")).json()

    _, [listed] = read_table(listing, "contact")
    _, [grouped] = read_table(by_day, "contact")
    details = {entry["label"]: entry["value"] for entry in page["editAside"][0]["facts"]}
    assert (listed[-1], grouped[-1]) == ("2026-12-17T00:00:00Z", "09:00")
    assert details["Call time"]["when"] == listed[-1]


async def test_details_and_list_send_the_same_instant_without_a_distance(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "near_calls", LEADS_AND_CONTACTS)
    now = datetime.now(UTC).replace(microsecond=0)
    calls = [now + timedelta(minutes=delta) for delta in (870, 25, -390, 25920)]
    contacts = [
        await add_row(druks_db, records.Contact, {"name": f"Call {index}", "called_at": at})
        for index, at in enumerate(calls)
    ]
    shown = []
    async with asgi_client(mount_app_files()) as client:
        for contact in contacts:
            page = (await client.get(f"/api/apps/near_calls/pages/contact/{contact}")).json()
            [called] = [
                entry for entry in page["editAside"][0]["facts"] if entry["label"] == "Call time"
            ]
            shown.append(called["value"])
        listing = (await client.get("/api/apps/near_calls/pages/contact")).json()
    assert [value["when"] for value in shown] == [
        at.isoformat().replace("+00:00", "Z") for at in calls
    ]
    assert all(value["value"] == "time" and "description" not in value for value in shown)
    table = next(block for block in listing["blocks"] if block["name"] == "contact")["blocks"][0]
    assert [row["cells"][-1] for row in table["rows"]] == shown[::-1]


async def test_the_title_line_reads_a_count_on_the_list_the_row_and_a_details_link(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "lead_line", LEADS_AND_CONTACTS)
    lead = await add_row(
        druks_db, records.Lead, {"code": "acme", "company": "Acme", "stage": "new"}
    )
    contact = await add_row(
        druks_db, records.Contact, {"name": "Ana", "_lead_id": lead, "lead": lead}
    )

    async with asgi_client(mount_app_files()) as client:
        table = await get_lead_table(client, "lead_line")
        page = (await client.get(f"/api/apps/lead_line/pages/lead/{lead}")).json()
        contact_page = (await client.get(f"/api/apps/lead_line/pages/contact/{contact}")).json()

    link = next(
        entry["value"]
        for entry in contact_page["editAside"][0]["facts"]
        if entry["label"] == "Lead"
    )
    assert link["link"]["subject"]["subjectId"] == str(lead)
    assert table["columns"][0]["label"] == "Customer"
    title = table["rows"][0]["cells"][0]
    assert title["description"] == page["description"] == link["description"] == "New · Calls 1"


async def test_an_app_view_shows_the_failure_under_a_key_without_a_line(
    manifests, declared_services, druks_db
):
    """The key gives the reason from the state cell."""
    app_file = (
        LEADS_AND_REPLIES
        + """
navigation: [Lead, by_state]
views:
  - name: by_state
    label: Leads by state
    description: Each lead under its state.
    table: {rows: Lead, group: status}
"""
    )
    _, lead = await add_lead(manifests, druks_db, "failed_view", app_file)
    await seed_run(
        druks_db, kind="failed_view.follow_up", subject=lead, state="failed", failure="No phone."
    )

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/failed_view/pages/by_state")).json()

    [row] = page["blocks"][0]["blocks"][0]["rows"]
    title, _, state = row["cells"]
    assert title["text"] == "One"
    assert title["work"]["failure"] == "No phone."


async def test_a_retry_restores_the_title_line(manifests, declared_services, druks_db):
    """The next read shows the lead's own line while work starts again."""
    records = await load_records(manifests, druks_db, "retry_line", LEADS_AND_CONTACTS)
    lead_id = await add_row(druks_db, records.Lead, {"code": "acme", "stage": "new"})
    lead = await druks_db.get(records.Lead, lead_id)
    await seed_run(
        druks_db, kind="retry_line.follow_up", subject=lead, state="failed", failure="No answer."
    )

    async with asgi_client(mount_app_files()) as client:
        before = await get_lead_table(client, "retry_line")
        await seed_run(druks_db, kind="retry_line.follow_up", subject=lead)
        after = await get_lead_table(client, "retry_line")

    assert before["rows"][0]["cells"][0]["work"]["failure"] == "No answer."
    assert after["rows"][0]["cells"][0]["description"] == "New · Calls 0"


async def test_a_failed_reply_keeps_the_line_of_the_lead(manifests, declared_services, druks_db):
    """The lead names the reply and keeps its stage. Only the reply shows the reason."""
    app_file = LEADS_AND_REPLIES.replace(
        "  - name: Lead",
        """  - name: Lead
    columns: [{field: company, description: "{{ record.stage }}"}, status]""",
    )
    app_file += "navigation: [Lead, Reply]\n"
    records, lead = await add_lead(manifests, druks_db, "reply_reason", app_file)
    reply = await add_reply(druks_db, records, lead)
    await seed_run(
        druks_db,
        kind="reply_reason.review_reply",
        subject=reply,
        state="failed",
        failure="No text.",
    )

    async with asgi_client(mount_app_files()) as client:
        leads = await get_lead_table(client, "reply_reason")
        replies = (await client.get("/api/apps/reply_reason/pages/reply")).json()

    title, state = leads["rows"][0]["cells"]
    assert title["description"] == "Won"
    assert title["related"][0]["label"] == "“Quote” failed"
    assert read_state(state) == "Won"
    [reply_row] = replies["blocks"][0]["blocks"][0]["rows"]
    assert reply_row["cells"][0]["work"]["failure"] == "No text."


async def test_a_path_column_takes_its_label_and_line_from_the_owner(
    manifests, declared_services, druks_db
):
    app_file = LEADS_AND_CONTACTS.replace(
        "- contacts.called_at",
        '- {field: contacts.name, label: People, description: "{{ record.company }}"}',
    )
    records = await load_records(manifests, druks_db, "contact_names", app_file)
    lead = await add_row(druks_db, records.Lead, {"code": "shop", "company": "Shop"})
    for name in ("Bo", "Cy", "Ana"):
        await add_row(druks_db, records.Contact, {"_lead_id": lead, "name": name})

    async with asgi_client(mount_app_files()) as client:
        table = await get_lead_table(client, "contact_names")

    cell = table["rows"][0]["cells"][2]
    assert table["columns"][2]["label"] == "People"
    assert (cell["text"], cell["description"]) == ("Ana, Bo and Cy", "Shop")


async def test_a_path_shows_a_web_address_as_its_words(manifests, declared_services, druks_db):
    app_file = LEADS_AND_CONTACTS.replace("- contacts.called_at", "- contacts.name")
    records = await load_records(manifests, druks_db, "contact_sites", app_file)
    lead = await add_row(druks_db, records.Lead, {"code": "shop"})
    address = "https://example.org/ana"
    await add_row(druks_db, records.Contact, {"_lead_id": lead, "name": address})

    async with asgi_client(mount_app_files()) as client:
        table = await get_lead_table(client, "contact_sites")

    assert table["rows"][0]["cells"][2]["text"] == address


async def test_the_line_of_a_key_shows_on_the_list_and_on_the_row_unless_its_value_is_empty(
    manifests, declared_services, druks_db
):
    tracker = COUNTED_ITEMS.replace(
        "columns: [name, items, open_items]",
        'columns: [{field: name, description: "Team {{ record.team }}"}, items]',
    )
    records = await load_records(manifests, druks_db, "key_line", tracker)
    await add_row(druks_db, records.Product, {"name": "No team"})
    product = await add_row(druks_db, records.Product, {"name": "Desk", "team": "Core"})

    async with asgi_client(mount_app_files()) as client:
        listing = (await client.get("/api/apps/key_line/pages/product")).json()
        page = (await client.get(f"/api/apps/key_line/pages/product/{product}")).json()

    [table] = listing["blocks"][0]["blocks"]
    lines = {row["cells"][0]["text"]: row["cells"][0]["description"] for row in table["rows"]}
    assert lines == {"Desk": "Team Core", "No team": ""}
    assert page["description"] == "Team Core"


async def test_only_a_number_column_aligns_at_the_end(manifests, declared_services, druks_db):
    """A count and a stored number align as numbers, and a text before the last column at
    the start."""
    tracker = COUNTED_ITEMS.replace(
        "{name: team, type: text}", "{name: team, type: text}\n      - {name: seats, type: number}"
    )
    tracker = tracker.replace("[name, items, open_items]", "[name, seats, team, items, roadmap]")
    records = await load_records(manifests, druks_db, "number_columns", tracker)
    await add_row(druks_db, records.Product, {"name": "Desk"})

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/number_columns/pages/product")).json()

    [table] = page["blocks"][0]["blocks"]
    assert [(column["label"], column["align"]) for column in table["columns"]] == [
        ("Name", "start"),
        ("Seats", "end"),
        ("Team", "start"),
        ("Items", "end"),
        ("Roadmap", "start"),
    ]


async def test_a_number_key_heads_its_column_at_the_start(manifests, declared_services, druks_db):
    """The key names the row in words, so its head stands over it."""
    app_file = SITES.replace(
        "{name: name, type: text, key: true}\n      - {name: summary, type: markdown}",
        "{name: number, type: number, key: true}\n      - {name: year, type: number}",
    )
    records = await load_records(manifests, druks_db, "numbered", app_file)
    await add_row(druks_db, records.Site, {"number": 1234567, "year": 2026})

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/numbered/pages/site")).json()

    [table] = page["blocks"][0]["blocks"]
    assert [(column["label"], column["align"]) for column in table["columns"]] == [
        ("Number", "start"),
        ("Year", "end"),
        ("Visits", "start"),
    ]


async def test_a_title_and_a_chip_each_have_their_own_picture(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "lead_images", LEADS_AND_CONTACTS)
    logo = await store_file("lead_images", "logo.png", "image/png")
    photo = await store_file("lead_images", "ana.png", "image/png")
    lead = await add_row(druks_db, records.Lead, {"code": "acme", "logo": logo})
    await add_row(druks_db, records.Contact, {"name": "Ana", "_lead_id": lead, "photo": photo})

    async with asgi_client(mount_app_files()) as client:
        table = await get_lead_table(client, "lead_images")

    title, [chip], _ = table["rows"][0]["cells"]
    assert title["image"]["id"] == logo.id
    assert chip["image"]["id"] == photo.id


@pytest.mark.parametrize(
    ("name", "columns", "labels"),
    [
        ("no_columns", "", ["Name", "Lead", "Call time"]),
        ("photo_column", "    columns: [name, photo]\n", ["Name", "Photo"]),
    ],
)
async def test_a_picture_has_a_column_only_when_columns_names_it(
    manifests, declared_services, druks_db, name, columns, labels
):
    """The picture before the name of the contact shows the photo already."""
    app_file = LEADS_AND_CONTACTS.replace("  - name: Contact\n", f"  - name: Contact\n{columns}")
    records = await load_records(manifests, druks_db, name, app_file)
    await add_row(druks_db, records.Contact, {"name": "Ana"})

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get(f"/api/apps/{name}/pages/contact")).json()

    shown, _ = read_table(page, "contact")
    assert shown == labels


async def test_a_tab_shows_the_cells_of_the_list(manifests, declared_services, druks_db):
    """The leads of an office have their picture, line, chips and failure in both."""
    app_file = LEADS_AND_CONTACTS.replace(
        "records:\n",
        """records:
  - name: Office
    fields:
      - {name: city, type: text, key: true, editable: true}
      - {name: leads, type: Lead, many: true}
""",
    )
    records = await load_records(manifests, druks_db, "office_tab", app_file)
    logo = await store_file("office_tab", "logo.png", "image/png")
    office = await add_row(druks_db, records.Office, {"city": "Lima"})
    leads = []
    for code in ("acme", "shop"):
        values = {"_office_id": office, "code": code, "stage": "new", "logo": logo}
        lead_id = await add_row(druks_db, records.Lead, values)
        await add_row(druks_db, records.Contact, {"name": "Ana", "_lead_id": lead_id})
        leads.append(await druks_db.get(records.Lead, lead_id))
    # The list puts a failure first, and the tab keeps the order of the ids.
    await seed_run(
        druks_db,
        kind="office_tab.follow_up",
        subject=leads[0],
        state="failed",
        failure="No address.",
    )

    async with asgi_client(mount_app_files()) as client:
        listing = await get_lead_table(client, "office_tab")
        page = (await client.get(f"/api/apps/office_tab/pages/office/{office}/leads")).json()

    cells = [row["cells"] for row in next(blocks_of(page, "table"))["rows"]]
    assert [row[0]["text"] for row in cells] == [row["cells"][0]["text"] for row in listing["rows"]]
    assert next(blocks_of(page, "list"))["items"][0]["detail"] == "No address."
    assert not cells[0][0]["work"]["failure"]
    assert [title["description"] for title, *_ in cells] == ["New · Calls 1"] * 2
    for title, [chip], _ in cells:
        assert (title["image"]["id"], chip["text"]) == (logo.id, "Ana")


async def test_only_visible_contacts_give_chips_and_path_values(
    manifests, declared_services, druks_db, monkeypatch
):
    records = await load_records(manifests, druks_db, "lead_access", LEADS_AND_CONTACTS)
    lead = await add_row(druks_db, records.Lead, {"code": "acme"})
    visible = await add_row(druks_db, records.Contact, {"name": "Ana", "_lead_id": lead})
    hidden = await add_row(
        druks_db,
        records.Contact,
        {"name": "Bo", "_lead_id": lead, "called_at": datetime(2026, 12, 30, tzinfo=UTC)},
    )
    hide_row(monkeypatch, records.Contact, hidden)

    async with asgi_client(mount_app_files()) as client:
        table = await get_lead_table(client, "lead_access")

    _, [chip], times = table["rows"][0]["cells"]
    assert chip["text"] == "Ana"
    assert chip["link"]["subject"] == {
        "subjectApp": "lead_access",
        "subjectType": "contact",
        "subjectId": str(visible),
    }
    assert times["text"] == ""


async def test_chips_and_a_path_each_read_the_listed_rows_once(
    manifests, declared_services, druks_db
):
    tracker = COUNTED_ITEMS.replace("name, items, open_items", "name, roadmap, roadmap.state")
    records = await load_records(manifests, druks_db, "item_reads", tracker)
    async with asgi_client(mount_app_files()) as client:
        for index in range(4):
            product = await add_row(druks_db, records.Product, {"name": str(index)})
            await add_row(
                druks_db, records.Item, {"_product_id": product, "code": "A", "state": "open"}
            )
            if index in (0, 3):
                async with record_queries(druks_db) as queries:
                    page = (await client.get("/api/apps/item_reads/pages/product")).json()

                _, rows = read_table(page, "product")
                assert [row[1:] for row in rows] == [[["A"], "Open"]] * (index + 1)
                assert len([query for query in queries if "item_reads_item" in query]) == 2


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"views": [{"calendar": {}}]}, "views.0.calendar.time: Field required"),
        ({"views": [{"calendar": {"time": "name"}}]}, "'name' gives no single time"),
        ({"views": [{"calendar": {"time": "first.day"}}]}, "'first' in 'first.day' lists no rows"),
        ({"views": [{"table": {}}, {"table": {}}]}, "Give 'table' once"),
        ({"views": [{"table": {"group": "team"}}]}, "'team' cannot group"),
        ({"views": [{"table": {"group": "status"}}]}, "No workflow works on 'Product'"),
        ({"views": [{"table": {"sort": ["-roadmap"]}}]}, "'-roadmap' cannot order"),
        ({"views": [{"table": {"sort": ["missing"]}}]}, "'missing' cannot order"),
        ({"views": [{"table": {"sort": ["notes"]}}]}, "A markdown field cannot order rows."),
        ({"views": [{"table": {"sort": ["name", "-name"]}}]}, "'name' occurs twice in sort"),
        ({"columns": ["name", "first.state"]}, "lists no rows"),
        ({"columns": ["name", "roadmap.estimates"]}, "gives no single value"),
        ({"columns": ["name", "roadmap.product"]}, "gives no single value"),
        ({"columns": ["name", {"field": "status", "description": "Open"}]}, "Remove 'description'"),
        (
            {"columns": [{"field": "name", "description": "{{ record.missing }}"}]},
            "no field 'missing'",
        ),
        ({"columns": [{"field": "name", "description": "{{ record.roadmap }}"}]}, "one text"),
        ({"columns": [{"field": "name", "label": ""}]}, "columns.0.label: String should have"),
        ({"fields": [{"name": "name", "type": "text", "image": True}]}, "holds no file"),
        (
            {
                "fields": [
                    {"name": name, "type": "file", "image": True} for name in ("logo", "photo")
                ]
            },
            "has two pictures",
        ),
    ],
)
def test_the_check_refuses_an_invalid_table(tmp_path, change, reason):
    """The check names the field or view that the list cannot show."""
    tracker = yaml.safe_load(COUNTED_ITEMS)
    product, item, _ = tracker["records"]
    product["fields"] += [
        {"name": "first", "type": "Item"},
        {"name": "notes", "type": "markdown"},
    ]
    item["fields"].append({"name": "product", "type": "Product"})
    product.update(change)
    path = tmp_path / "tracker.yaml"
    path.write_text(
        yaml.safe_dump({"kind": "App", "apiVersion": "druks/v1", "name": "tracker", **tracker})
    )

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    assert reason in str(refused.value)


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        # Only the first of two tables counts.
        (
            [{"views": [{"table": {}}, {"table": {"sort": ["missing"]}}]}, {}],
            [("records.0.views", "The record has more than one table. Give 'table' once.")],
        ),
        (
            [{"columns": ["name", "missing", "missing"]}, {}],
            [
                (
                    "records.0.columns",
                    "The column 'missing' of 'Product' is no field of the record. Name a field "
                    "of the record, or 'status'.",
                ),
                (
                    "records.0.columns",
                    "The column 'missing' of 'Product' is here twice. Name it once.",
                ),
            ],
        ),
        # The tables of the app come after each other view.
        (
            [
                {"views": [{"table": {"sort": ["name", "name"]}}]},
                {"views": [{"timeline": {"time": "code"}}]},
            ],
            [
                (
                    "records.1.views.0.timeline.time",
                    "'code' gives no single time. Name one field of type 'time' of the record.",
                ),
                ("records.0.views.0.table.sort.1", "'name' occurs twice in sort. Name it once."),
            ],
        ),
    ],
)
def test_the_check_refuses_each_part_of_a_list_once_and_the_tables_last(
    tmp_path, changes, expected
):
    tracker = yaml.safe_load(COUNTED_ITEMS)
    for record, change in zip(tracker["records"], changes, strict=False):
        record.update(change)
    path = tmp_path / "tracker.yaml"
    path.write_text(
        yaml.safe_dump({"kind": "App", "apiVersion": "druks/v1", "name": "tracker", **tracker})
    )

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    assert [(refusal.key, refusal.reason) for refusal in refused.value.refusals] == expected


def test_the_check_refuses_a_path_to_a_markdown_field(tmp_path):
    path = tmp_path / "desk.yaml"
    path.write_text(
        APP_FILE
        + LEADS_AND_CONTACTS.replace("- contacts.called_at", "- contacts.notes").replace(
            "{name: called_at, type: time, label: Call time}", "{name: notes, type: markdown}"
        )
    )

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    assert str(refused.value) == (
        f"{path}: records.0.columns: The column 'contacts.notes' of 'Lead' is a markdown "
        "field, and a cell of a list holds one line. Remove the column, or give the field "
        "the type 'text'."
    )


@pytest.mark.parametrize("option", ["label", "description"])
def test_the_check_refuses_a_label_and_a_line_on_a_key_that_a_title_replaces(tmp_path, option):
    path = tmp_path / "desk.yaml"
    path.write_text(
        APP_FILE
        + LEADS_AND_CONTACTS.replace("- contacts.called_at", f"- {{field: code, {option}: Code}}")
    )

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    assert str(refused.value) == (
        f"{path}: records.0.columns.2.{option}: The list shows the title 'company' in place "
        f"of the key 'code'. Remove '{option}' from 'code'."
    )


@pytest.mark.parametrize(
    ("entry", "change", "reason"),
    [
        ("Lead, calls_by_lead, Call", "Lead, missing", "navigation.1: 'missing'"),
        ("rows: Call, ", "", "views.0.table.rows: Field required"),
        ("rows: Call", "rows: Missing", "views.0.table.rows: 'Missing' names no record"),
        (
            "records:",
            "records:\n  - {name: calls_by_lead, fields: [{name: note, type: text}]}",
            "views.0.name: 'calls_by_lead' names a record",
        ),
        ("calls_by_lead", "lead", "views.0.name: 'lead' names a record"),
        (
            "views:",
            """views:
  - name: calls_by_lead
    label: Calls
    description: Each call.
    table: {rows: Call}""",
            "The name 'calls_by_lead' is here twice",
        ),
        ("group: lead", "group: minutes", "views.0.table.group: 'minutes' cannot group"),
    ],
)
def test_the_check_refuses_an_invalid_app_view(tmp_path, entry, change, reason):
    """The check names the invalid entry in the App file."""
    path = tmp_path / "desk.yaml"
    path.write_text(APP_FILE.replace("peer_tracker", "desk") + CALLS.replace(entry, change))

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    assert reason in str(refused.value)


def test_a_label_is_the_words_of_the_name_or_what_the_author_wrote():
    assert spec.make_label("crm_url") == "Crm url"
    assert spec.make_label("NotionPage") == "Notion page"
    assert spec.Entry(name="is_hot", type="boolean", label="is_HOT").get_label() == "is_HOT"
    assert spec.choice_label("in_progress") == "In progress"
    assert spec.choice_label("VIP") == "VIP"
    assert spec.choice_label("North-America") == "North America"


@pytest.mark.parametrize(
    ("labels", "singular", "plural"),
    [
        ({"label": "CRM lead"}, "CRM lead", "CRM leads"),
        ({"label": "Firma", "labelPlural": "Firmen"}, "Firma", "Firmen"),
    ],
)
def test_a_count_has_the_words_of_the_author(labels, singular, plural):
    record = spec.Record(name="Job", fields=[], **labels)
    assert record.get_count(0) == f"No {plural}"
    assert record.get_count(1) == f"1 {singular}"
    assert record.get_count(10_000) == f"10,000 {plural}"


async def test_choices_have_words_in_the_list_and_in_the_edit_without_changing_the_value(
    manifests, declared_services, druks_db
):
    leads = LEADS_AND_CONTACTS.replace("[new, answered]", "[new, in_progress]")
    records = await load_records(manifests, druks_db, "lead_words", leads)
    lead = await add_row(
        druks_db, records.Lead, {"company": "Shop", "code": "a", "stage": "in_progress"}
    )
    async with asgi_client(mount_app_files()) as client:
        table = await get_lead_table(client, "lead_words")
        page = (await client.get(f"/api/apps/lead_words/pages/lead/{lead}")).json()
    assert table["rows"][0]["cells"][0]["description"] == "In progress · Calls 0"
    _, fields = read_row_form(page)
    stage = fields["stage"]
    assert stage["value"] == "in_progress"
    assert [option["label"] for option in stage["options"]] == ["New", "In progress"]


@pytest.mark.parametrize(
    ("width", "layout"), [(1, "items"), (2, "ledger"), (5, "wide"), (6, "sheet")]
)
async def test_empty_columns_count_towards_the_layout_and_the_time_heads_a_coded_list(
    manifests, declared_services, druks_db, width, layout
):
    name = f"arrival_{width}"
    fields = "".join(f"      - {{name: note_{i}, type: text}}\n" for i in range(width - 1))
    records = await load_records(
        manifests,
        druks_db,
        name,
        """
records:
  - name: Arrival
    fields:
      - {name: code, type: slug, key: true}
      - {name: starts_at, type: time, editable: true}
"""
        + fields,
    )
    starts = datetime(2026, 3, 5, 10, tzinfo=UTC)
    await add_row(druks_db, records.Arrival, {"code": "box-2", "starts_at": starts})
    async with asgi_client(mount_app_files()) as client:
        home = (await client.get(f"/api/apps/{name}/pages")).json()
    assert home["listLayout"] == layout
    [section] = home["blocks"]
    [table] = section["blocks"]
    [line] = table["rows"]
    title, key, *rest = line["cells"]
    assert title["isTitle"] and title["link"]["subject"]["subjectType"] == "arrival"
    assert title["text"] != "box-2"
    assert key["text"] == "box-2" and len(rest) == width - 1


@pytest.mark.parametrize(
    ("number", "words"),
    [(2026, "2026"), (1.5, "1.5"), (1234567.891, "1,234,567.891"), (-0.125, "−0.125")],
)
def test_a_number_shows_the_digits_that_it_has(number, words):
    assert cells.get_cell_text(ui.NumberValue(number), ZoneInfo("UTC")) == words


SITES = """
records:
  - name: Site
    fields:
      - {name: name, type: text, key: true}
      - {name: summary, type: markdown}
      - {name: script, type: markdown, hidden: true}
      - {name: source, type: file, hidden: true}
      - {name: cursor, type: text, hidden: true}
      - {name: visits, type: Visit, many: true}
  - name: Visit
    columns: [name]
    fields:
      - {name: name, type: text, key: true}
      - {name: place, type: text}
      - {name: raw, type: text, hidden: true}
navigation: [Site]
instructions:
  - name: read_site
    prompt: Read the site.
    outputs: [{name: script}]
workflows:
  - name: read
    record: Site
    steps:
      - {name: read, instruction: read_site}
"""


async def test_a_fraction_in_a_column_pads_no_other_number(manifests, declared_services, druks_db):
    app_file = SITES.replace(
        "      - {name: summary, type: markdown}\n",
        "      - {name: depths, type: number, many: true}\n",
    )
    records = await load_records(manifests, druks_db, "depths", app_file)
    await add_row(druks_db, records.Site, {"name": "Atlas", "depths": [4, 4.5]})
    await add_row(druks_db, records.Site, {"name": "Birch", "depths": [8]})

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/depths/pages/site")).json()

    cells = [row["cells"][1] for row in page["blocks"][0]["blocks"][0]["rows"]]
    assert sorted(cell.get("entries") or [cell["text"]] for cell in cells) == [
        ["4", "4.5"],
        ["8"],
    ]


async def test_no_page_shows_a_hidden_field(manifests, declared_services, druks_db):
    records = await load_records(manifests, druks_db, "sites", SITES)
    source = await store_file("sites", "raw.json", "application/json")
    site = await add_row(
        druks_db,
        records.Site,
        {
            "name": "Atlas",
            "summary": "A map.",
            "script": "secret-script",
            "source": source,
            "cursor": "secret-cursor",
        },
    )
    await add_row(
        druks_db,
        records.Visit,
        {"_site_id": site, "name": "First", "place": "Oslo", "raw": "secret-raw"},
    )

    async with asgi_client(mount_app_files()) as client:
        pages = [
            await client.get(f"/api/apps/sites/pages/{path}")
            for path in ("site", f"site/{site}", f"site/{site}/visits")
        ]

    sites, overview, visits = [page.text for page in pages]
    assert "Atlas" in sites
    assert "A map." in overview
    assert "Oslo" in visits
    for page in (sites, overview, visits):
        assert "secret" not in page
        assert "raw.json" not in page
    # The document of a call shows on the page of its run.
    assert not get_app("sites").instructions.get("sites.read_site").contract.document


async def test_a_list_shows_a_hidden_field_that_its_columns_name(
    manifests, declared_services, druks_db
):
    app_file = SITES.replace("  - name: Site\n", "  - name: Site\n    columns: [name, cursor]\n")
    records = await load_records(manifests, druks_db, "site_columns", app_file)
    await add_row(druks_db, records.Site, {"name": "Atlas", "cursor": "page-2"})

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/site_columns/pages/site")).json()

    assert "page-2" in str(read_table(page, "site"))


async def test_a_hidden_text_does_not_name_a_row_with_no_key(
    manifests, declared_services, druks_db
):
    app_file = """
records:
  - name: Reading
    fields:
      - {name: raw, type: text, hidden: true}
      - {name: place, type: text}
navigation: [Reading]
instructions:
  - name: read
    prompt: Read it.
    outputs: [{name: raw}]
workflows:
  - name: read
    record: Reading
    steps:
      - {name: read, instruction: read}
"""
    records = await load_records(manifests, druks_db, "readings", app_file)
    reading = await add_row(druks_db, records.Reading, {"raw": "secret-raw", "place": "Oslo"})

    async with asgi_client(mount_app_files()) as client:
        listing = await client.get("/api/apps/readings/pages/reading")
        page = await client.get(f"/api/apps/readings/pages/reading/{reading}")

    assert page.json()["title"] == "Oslo"
    assert "secret" not in listing.text + page.text


@pytest.mark.parametrize(
    ("entry", "change"),
    [
        ("name: name, type: text, key: true", "name: name, type: text, key: true, hidden: true"),
        ("name: cursor, type: text", "name: cursor, type: text, editable: true"),
        ("name: cursor, type: text", "name: cursor, type: text, status: true"),
        ("name: source, type: file", "name: source, type: file, image: true"),
        ("type: Visit, many: true", "type: Visit, many: true, hidden: true"),
    ],
)
def test_the_check_refuses_to_hide_what_a_page_always_shows(tmp_path, entry, change):
    path = tmp_path / "desk.yaml"
    path.write_text(APP_FILE + SITES.replace(entry, change, 1))

    with pytest.raises(ManifestError, match="hidden: Druks always shows a key"):
        check_manifests([path])
