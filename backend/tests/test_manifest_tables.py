from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
import yaml
from druks import ui
from druks.accounts.models import Account
from druks.manifests.check import check_manifests
from druks.manifests.exceptions import ManifestError
from druks.registry import get_app
from druks.testing import asgi_client, seed_run
from sqlalchemy import event
from sqlalchemy.ext.hybrid import hybrid_method
from test_manifest_apps import (
    APP_FILE,
    add_row,
    call_as,
    load_records,
    mount_app_files,
    read_cells,
    read_question_card,
    read_row_form,
    read_table,
    seed_question,
    store_file,
)
from test_manifest_counts import TRACKER
from test_manifest_row_status import DESK as REPLY_DESK
from test_manifest_row_status import add_lead, add_reply

DESK = """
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


async def test_an_app_view_shows_the_strip_and_the_record_columns(
    manifests, declared_services, druks_db
):
    """The view has its own heading and a link to the row. Only the list can add a row."""
    records = await load_records(manifests, druks_db, "desk_view", CALLS)
    call = await add_row(druks_db, records.Call, {"code": "First", "minutes": 5})

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/desk_view/pages/calls_by_lead")).json()

    assert (page["title"], page["description"]) == ("Calls by lead", "Each call, under its lead.")
    assert not page["controls"]
    strip, section = page["blocks"]
    [metric] = strip["metrics"]
    assert (metric["label"], metric["value"]["number"]) == ("Calls", 1)
    assert section["title"] == "By lead"
    [table] = section["blocks"]
    assert [column["label"] for column in table["columns"]] == ["Code", "Length"]
    assert read_cells(table) == [[("First", str(call)), 5]]


async def test_an_app_view_orders_rows_without_pages_by_a_count(
    manifests, declared_services, druks_db
):
    """The items with the most estimates come first."""
    tracker = TRACKER.replace(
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
        page = (await client.get("/api/item_estimates/pages/by_estimates")).json()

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
        page = (await client.get("/api/call_groups/pages/calls_by_lead")).json()

    _, section = page["blocks"]
    [table] = section["blocks"]
    assert [row["cells"][1]["number"] for row in table["rows"]] == [4, 2, 3, 6, 8]
    *groups, missing = [row["group"] for row in table["rows"]]
    assert [(head["text"], head["link"]["subject"]) for head in groups] == [
        ("Apex", {"subjectType": "lead", "subjectId": str(apex)}),
        ("Apex", {"subjectType": "lead", "subjectId": str(apex)}),
        ("Apex", {"subjectType": "lead", "subjectId": str(other)}),
        ("Zed", {"subjectType": "lead", "subjectId": str(zed)}),
    ]
    assert missing == "No value for Lead"


async def test_a_view_shows_only_visible_calls_and_lead_titles(
    manifests, declared_services, druks_db, monkeypatch
):
    """A hidden lead gives no heading. A hidden call gives no row or count."""
    records = await load_records(manifests, druks_db, "call_access", CALLS)
    lead = await add_row(druks_db, records.Lead, {"code": "Private"})
    visible = await add_row(druks_db, records.Call, {"code": "Open", "lead": lead})
    hidden = await add_row(druks_db, records.Call, {"code": "Closed"})
    # The page asks the rule for one row, and for the rows of a query.
    is_visible_to = hybrid_method(lambda row, account: row.id != hidden)
    monkeypatch.setattr(records.Call, "is_visible_to", is_visible_to)
    is_visible_to = hybrid_method(lambda row, account: row.id != lead)
    monkeypatch.setattr(records.Lead, "is_visible_to", is_visible_to)

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/call_access/pages/calls_by_lead")).json()

    strip, section = page["blocks"]
    assert strip["metrics"][0]["value"]["number"] == 1
    [row] = section["blocks"][0]["rows"]
    assert row["cells"][0]["link"]["subject"]["subjectId"] == str(visible)
    assert row["group"] == "No value for Lead"


async def test_a_record_groups_by_link_without_app_views(manifests, declared_services, druks_db):
    """The record table can group by lead with the same pages and column."""
    desk = DESK.replace(
        "  - name: Contact\n", "  - name: Contact\n    views: [{table: {group: lead}}]\n"
    )
    records = await load_records(manifests, druks_db, "contact_groups", desk)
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
        page = (await client.get("/api/contact_groups/pages/contact")).json()

    [row] = page["blocks"][0]["blocks"][0]["rows"]
    assert row["group"] == row["cells"][1]
    assert row["group"]["text"] == "Shop"


GROUPED_DESK = REPLY_DESK.replace(
    "  - name: Lead",
    "  - name: Lead\n    views: [{table: {group: status, sort: [company]}}]",
).replace("[New, Won]", "[Won, New]")


async def get_lead_table(client, name):
    page = (await client.get(f"/api/{name}/pages/lead")).json()
    return page["blocks"][0]["blocks"][0]


async def test_status_groups_put_work_before_choices_then_other_words_in_order(
    manifests, declared_services, druks_db
):
    """The list uses the state of each lead even without a status column."""
    desk = GROUPED_DESK.replace("    views:", "    columns: [company]\n    views:")
    records = await load_records(manifests, druks_db, "by_status", desk)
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


async def test_needs_you_shows_the_longest_wait_first(manifests, declared_services, druks_db):
    """The time of the question comes before ``sort`` in "Needs you"."""
    records = await load_records(manifests, druks_db, "by_wait", GROUPED_DESK)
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
        ("Needs you", "Zed"),
        ("Needs you", "Acme"),
        ("Needs you", "Beta"),
    ]


async def test_a_lead_moves_to_needs_you_when_a_reply_waits(manifests, declared_services, druks_db):
    """A fresh read puts the lead under the state of its reply."""
    records, lead = await add_lead(manifests, druks_db, "reply_group", GROUPED_DESK)
    reply = await add_reply(druks_db, records, lead)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    async with call_as(ana) as client:
        before = await get_lead_table(client, "reply_group")
        await seed_question(druks_db, "reply_group.review_reply", reply, ana)
        after = await get_lead_table(client, "reply_group")

    assert before["rows"][0]["group"] == "Won"
    [row] = after["rows"]
    assert row["group"] == "Needs you"
    assert row["cells"][-1]["status"]["row"]["label"] == "Quote"


async def test_leads_with_no_status_come_last(manifests, declared_services, druks_db):
    """A lead with no word follows the words of a field without choices."""
    desk = GROUPED_DESK.replace("choices: [Won, New]", "type: text")
    records = await load_records(manifests, druks_db, "empty_status", desk)
    await add_row(druks_db, records.Lead, {"company": "Acme"})
    await add_row(druks_db, records.Lead, {"company": "Beta", "stage": "Won"})
    await add_row(druks_db, records.Lead, {"company": "Cove", "stage": "New"})

    async with asgi_client(mount_app_files()) as client:
        table = await get_lead_table(client, "empty_status")

    assert [row["group"] for row in table["rows"]] == ["New", "Won", "No value for Status"]


@pytest.mark.parametrize("group", ["Working", "Failed"])
async def test_status_groups_use_the_same_number_of_queries_for_one_lead_and_many(
    manifests, declared_services, druks_db, group
):
    """A read gets the state of the leads and of their replies in batches, for the
    groups and for the lines of the failures."""
    name = f"group_reads_{group.lower()}"
    records = await load_records(manifests, druks_db, name, GROUPED_DESK)
    queries = []

    def record_query(connection, cursor, statement, parameters, context, executemany):
        """Record each statement that the page sends to the database."""
        queries.append(statement)

    connection = druks_db.bind.sync_connection
    counts = []
    async with asgi_client(mount_app_files()) as client:
        for companies in (["Acme"], ["Beta", "Cove", "Dune"]):
            for company in companies:
                lead_id = await add_row(druks_db, records.Lead, {"company": company})
                lead = await druks_db.get(records.Lead, lead_id)
                if group == "Failed":
                    await seed_run(
                        druks_db,
                        kind=f"{name}.follow_up",
                        subject=lead,
                        state="failed",
                        failure=f"No address for {company}.",
                    )
                else:
                    reply = await add_reply(druks_db, records, lead)
                    await seed_run(druks_db, kind=f"{name}.review_reply", subject=reply)
            queries.clear()
            event.listen(connection, "before_cursor_execute", record_query)
            try:
                table = await get_lead_table(client, name)
            finally:
                event.remove(connection, "before_cursor_execute", record_query)
            counts.append(len(queries))

    assert [row["group"] for row in table["rows"]] == [group] * 4
    if group == "Failed":
        for row in table["rows"]:
            title = row["cells"][0]
            assert title["description"] == f"No address for {title['text']}."
    assert 0 < counts[0] == counts[1]


async def test_groups_follow_the_choices_and_keep_priority_inside_each_group(
    manifests, declared_services, druks_db
):
    desk = DESK.replace("    columns:", "    views: [{table: {group: stage}}]\n    columns:")
    records = await load_records(manifests, druks_db, "by_stage", desk)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    first = await add_row(druks_db, records.Lead, {"code": "first", "stage": "new"})
    await seed_question(
        druks_db, "by_stage.follow_up", await druks_db.get(records.Lead, first), ana
    )
    await add_row(druks_db, records.Lead, {"code": "second", "stage": "new"})
    await add_row(druks_db, records.Lead, {"code": "last", "stage": "answered"})

    async with call_as(ana) as client:
        table = await get_lead_table(client, "by_stage")

    assert [(row["group"], row["cells"][0]["text"]) for row in table["rows"]] == [
        ("new", "first"),
        ("new", "second"),
        ("answered", "last"),
    ]


@pytest.mark.parametrize("is_descending", [False, True])
async def test_local_days_have_relative_headings_and_no_time_comes_last(
    manifests, declared_services, druks_db, is_descending
):
    order = "-follow_up_at" if is_descending else "follow_up_at"
    desk = DESK.replace(
        "    columns:",
        f"    views: [{{table: {{group: follow_up_at, sort: [{order}]}}}}]\n    columns:",
    )
    app = "newest_day" if is_descending else "oldest_day"
    records = await load_records(manifests, druks_db, app, desk)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    ana.timezone = "Asia/Tokyo"
    today = datetime.now(ZoneInfo(ana.timezone)).replace(hour=1, minute=0)
    headings = []
    for offset, prefix in [(-1, "Yesterday"), (0, "Today"), (1, "Tomorrow")]:
        local = today + timedelta(days=offset)
        headings.append(f"{prefix} · {local:%a %-d %b}")
        await add_row(
            druks_db, records.Lead, {"code": prefix, "follow_up_at": local.astimezone(UTC)}
        )
    await add_row(druks_db, records.Lead, {"code": "later"})

    async with call_as(ana) as client:
        table = await get_lead_table(client, app)

    if is_descending:
        headings.reverse()
    assert [row["group"] for row in table["rows"]] == [*headings, "No value for Follow up at"]


async def test_sort_by_a_stored_field_replaces_question_priority(
    manifests, declared_services, druks_db
):
    desk = DESK.replace(
        "    columns:", "    views: [{table: {group: stage, sort: [-company]}}]\n    columns:"
    )
    records = await load_records(manifests, druks_db, "by_company", desk)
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

    assert [row["cells"][0]["text"] for row in table["rows"]] == ["Zed", "Apex"]


async def test_sort_by_a_count_then_a_name(manifests, declared_services, druks_db):
    tracker = TRACKER.replace(
        "    columns:", "    views: [{table: {sort: [-items, name]}}]\n    columns:"
    )
    records = await load_records(manifests, druks_db, "by_size", tracker)
    for name in ("Beta", "Alpha", "Absent"):
        product = await add_row(druks_db, records.Product, {"name": name})
        if name != "Absent":
            await add_row(druks_db, records.Item, {"_product_id": product, "code": "A"})

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/by_size/pages/product")).json()

    _, rows = read_table(page, "product")
    assert [row[0][0] for row in rows] == ["Alpha", "Beta", "Absent"]


@pytest.mark.parametrize(
    ("group", "expected"),
    [("", "Wed 30 Dec, 09:00 and Wed 30 Dec, 12:00"), ("follow_up_at", "09:00 and 12:00")],
)
async def test_a_path_orders_distinct_local_times_and_omits_the_group_day(
    manifests, declared_services, druks_db, group, expected
):
    desk = DESK
    if group:
        desk = desk.replace(
            "    columns:", "    views: [{table: {group: follow_up_at}}]\n    columns:"
        )
    app = "call_hours" if group else "call_dates"
    records = await load_records(manifests, druks_db, app, desk)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    ana.timezone = "Asia/Tokyo"
    day = datetime(2026, 12, 30, tzinfo=UTC)
    lead = await add_row(druks_db, records.Lead, {"code": "acme", "follow_up_at": day})
    for name, hour in [("A", 3), ("B", 0), ("C", 3)]:
        await add_row(
            druks_db,
            records.Contact,
            {"_lead_id": lead, "name": name, "called_at": day.replace(hour=hour)},
        )

    async with call_as(ana) as client:
        table = await get_lead_table(client, app)

    assert table["columns"][2]["label"] == "Call time"
    assert table["rows"][0]["cells"][2]["text"] == expected


async def test_the_title_line_reads_a_count_on_the_list_the_row_and_a_details_link(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "lead_line", DESK)
    lead = await add_row(
        druks_db, records.Lead, {"code": "acme", "company": "Acme", "stage": "new"}
    )
    contact = await add_row(
        druks_db, records.Contact, {"name": "Ana", "_lead_id": lead, "lead": lead}
    )

    async with asgi_client(mount_app_files()) as client:
        table = await get_lead_table(client, "lead_line")
        page = (await client.get(f"/api/lead_line/pages/lead/{lead}")).json()
        other = (await client.get(f"/api/lead_line/pages/contact/{contact}")).json()

    form, _ = read_row_form(other)
    link = next(entry["value"] for entry in form["fields"] if entry["label"] == "Lead")
    assert link["link"]["subject"]["subjectId"] == str(lead)
    assert table["columns"][0]["label"] == "Customer"
    title = table["rows"][0]["cells"][0]
    assert title["description"] == page["description"] == link["description"] == "new · Calls 1"


async def test_a_failure_replaces_the_title_line_without_a_status_column(
    manifests, declared_services, druks_db
):
    """The list shows the reason from the failure card under the company name."""
    records = await load_records(manifests, druks_db, "lead_reason", DESK)
    lead_id = await add_row(
        druks_db, records.Lead, {"code": "acme", "company": "Acme", "stage": "new"}
    )
    lead = await druks_db.get(records.Lead, lead_id)
    await seed_run(
        druks_db, kind="lead_reason.follow_up", subject=lead, state="failed", failure="No address."
    )

    async with asgi_client(mount_app_files()) as client:
        table = await get_lead_table(client, "lead_reason")
        page = (await client.get(f"/api/lead_reason/pages/lead/{lead_id}")).json()

    title = table["rows"][0]["cells"][0]
    assert title["description"] == read_question_card(page)["status"]["failure"] == "No address."


async def test_an_app_view_shows_the_failure_under_a_key_without_a_line(
    manifests, declared_services, druks_db
):
    """The key gives the reason from the state cell."""
    desk = (
        REPLY_DESK
        + """
navigation: [Lead, by_state]
views:
  - name: by_state
    label: Leads by state
    description: Each lead under its state.
    table: {rows: Lead, group: status}
"""
    )
    _, lead = await add_lead(manifests, druks_db, "failed_view", desk)
    await seed_run(
        druks_db, kind="failed_view.follow_up", subject=lead, state="failed", failure="No phone."
    )

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/failed_view/pages/by_state")).json()

    [row] = page["blocks"][0]["blocks"][0]["rows"]
    title, _, state = row["cells"]
    assert title["text"] == "One"
    assert title["description"] == state["status"]["failure"] == "No phone."


async def test_a_retry_restores_the_title_line(manifests, declared_services, druks_db):
    """The next read shows the lead's own line while work starts again."""
    records = await load_records(manifests, druks_db, "retry_line", DESK)
    lead_id = await add_row(druks_db, records.Lead, {"code": "acme", "stage": "new"})
    lead = await druks_db.get(records.Lead, lead_id)
    await seed_run(
        druks_db, kind="retry_line.follow_up", subject=lead, state="failed", failure="No answer."
    )

    async with asgi_client(mount_app_files()) as client:
        before = await get_lead_table(client, "retry_line")
        await seed_run(druks_db, kind="retry_line.follow_up", subject=lead)
        after = await get_lead_table(client, "retry_line")

    assert before["rows"][0]["cells"][0]["description"] == "No answer."
    assert after["rows"][0]["cells"][0]["description"] == "new · Calls 0"


async def test_a_failed_reply_leaves_the_lead_its_own_line(manifests, declared_services, druks_db):
    """The reply shows its failure. The lead names the reply and keeps its stage."""
    desk = REPLY_DESK.replace(
        "  - name: Lead",
        """  - name: Lead
    columns: [{field: company, description: "{{ record.stage }}"}, status]""",
    )
    desk += "navigation: [Lead, Reply]\n"
    records, lead = await add_lead(manifests, druks_db, "reply_reason", desk)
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
        replies = (await client.get("/api/reply_reason/pages/reply")).json()

    title, state = leads["rows"][0]["cells"]
    assert ui.SubjectStatus.model_validate(state).to_markdown() == "Quote failed"
    assert title["description"] == "Won"
    [reply_row] = replies["blocks"][0]["blocks"][0]["rows"]
    assert reply_row["cells"][0]["description"] == "No text."


async def test_a_path_column_takes_its_label_and_line_from_the_owner(
    manifests, declared_services, druks_db
):
    desk = DESK.replace(
        "- contacts.called_at",
        '- {field: contacts.name, label: People, description: "{{ record.company }}"}',
    )
    records = await load_records(manifests, druks_db, "contact_names", desk)
    lead = await add_row(druks_db, records.Lead, {"code": "shop", "company": "Shop"})
    for name in ("Bo", "Cy", "Ana"):
        await add_row(druks_db, records.Contact, {"_lead_id": lead, "name": name})

    async with asgi_client(mount_app_files()) as client:
        table = await get_lead_table(client, "contact_names")

    cell = table["rows"][0]["cells"][2]
    assert table["columns"][2]["label"] == "People"
    assert (cell["text"], cell["description"]) == ("Ana, Bo and Cy", "Shop")


async def test_a_column_leaves_a_line_empty_when_the_template_cannot_give_text(
    manifests, declared_services, druks_db
):
    desk = DESK.replace("{{ record.stage }} · Calls {{ record.calls }}", "{{ 10 / record.calls }}")
    records = await load_records(manifests, druks_db, "empty_line", desk)
    await add_row(druks_db, records.Lead, {"code": "acme"})

    async with asgi_client(mount_app_files()) as client:
        table = await get_lead_table(client, "empty_line")

    assert table["rows"][0]["cells"][0]["description"] == ""


async def test_a_title_and_a_chip_each_have_their_own_picture(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "lead_images", DESK)
    logo = await store_file("lead_images", "logo.png", "image/png")
    photo = await store_file("lead_images", "ana.png", "image/png")
    lead = await add_row(druks_db, records.Lead, {"code": "acme", "logo": logo})
    await add_row(druks_db, records.Contact, {"name": "Ana", "_lead_id": lead, "photo": photo})

    async with asgi_client(mount_app_files()) as client:
        table = await get_lead_table(client, "lead_images")

    title, [chip], _ = table["rows"][0]["cells"]
    assert title["image"]["id"] == logo.id
    assert chip["image"]["id"] == photo.id


async def test_only_visible_contacts_give_chips_and_path_values(
    manifests, declared_services, druks_db, monkeypatch
):
    records = await load_records(manifests, druks_db, "lead_access", DESK)
    lead = await add_row(druks_db, records.Lead, {"code": "acme"})
    visible = await add_row(druks_db, records.Contact, {"name": "Ana", "_lead_id": lead})
    hidden = await add_row(
        druks_db,
        records.Contact,
        {"name": "Bo", "_lead_id": lead, "called_at": datetime(2026, 12, 30, tzinfo=UTC)},
    )
    monkeypatch.setattr(
        records.Contact, "is_visible_to", lambda account: records.Contact.id != hidden
    )

    async with asgi_client(mount_app_files()) as client:
        table = await get_lead_table(client, "lead_access")

    _, [chip], times = table["rows"][0]["cells"]
    assert chip["text"] == "Ana"
    assert chip["link"]["subject"] == {"subjectType": "contact", "subjectId": str(visible)}
    assert times["text"] == ""


async def test_chips_and_a_path_each_read_the_listed_rows_once(
    manifests, declared_services, druks_db
):
    tracker = TRACKER.replace("name, items, open_items", "name, roadmap, roadmap.state")
    records = await load_records(manifests, druks_db, "item_reads", tracker)
    queries = []

    def record_query(connection, cursor, statement, parameters, context, executemany):
        if "item_reads_item" in statement:
            queries.append(statement)

    async with asgi_client(mount_app_files()) as client:
        for index in range(4):
            product = await add_row(druks_db, records.Product, {"name": str(index)})
            await add_row(
                druks_db, records.Item, {"_product_id": product, "code": "A", "state": "open"}
            )
            if index not in (0, 3):
                continue
            queries.clear()
            connection = druks_db.bind.sync_connection
            event.listen(connection, "before_cursor_execute", record_query)
            try:
                page = (await client.get("/api/item_reads/pages/product")).json()
            finally:
                event.remove(connection, "before_cursor_execute", record_query)

            _, rows = read_table(page, "product")
            assert [row[1:] for row in rows] == [[["A"], "open"]] * (index + 1)
            assert len(queries) == 2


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
        ({"columns": ["name", "first.state"]}, "lists no rows"),
        ({"columns": ["name", "roadmap.estimates"]}, "gives no single value"),
        ({"columns": ["name", "roadmap.product"]}, "gives no single value"),
        ({"columns": ["name", {"field": "status", "description": "Open"}]}, "Remove 'description'"),
        (
            {"columns": [{"field": "name", "description": "{{ record.missing }}"}]},
            "no field 'missing'",
        ),
        ({"columns": [{"field": "name", "description": "{{ record.roadmap }}"}]}, "one text"),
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
    tracker = yaml.safe_load(TRACKER)
    product, item, _ = tracker["records"]
    product["fields"].append({"name": "first", "type": "Item"})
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
