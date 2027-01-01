from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from conftest import hide_row, record_queries
from druks.accounts.models import Account
from druks.testing import asgi_client, seed_run
from sqlalchemy.ext.hybrid import hybrid_method
from test_manifest_apps import (
    add_row,
    call_as,
    load_records,
    mount_app_files,
    seed_question,
    store_file,
)
from test_manifest_counts import COUNTED_ITEMS
from test_manifest_tables import LEADS_AND_CONTACTS

LEADS_TO_FOLLOW_UP = LEADS_AND_CONTACTS.replace(
    "    columns:", "    views: [{table: {}}, {calendar: {time: follow_up_at}}]\n    columns:"
).replace("follow_up_at, type: time", "follow_up_at, type: time, label: Follow up")
NOW = datetime(2026, 12, 31, 14, tzinfo=UTC)


async def read_overview(client, name):
    """The blocks of the rows that wait or failed, and the sections of what comes
    next, at a fixed time."""
    with (
        patch("druks.manifests.pages.datetime", wraps=datetime) as clock,
        patch("druks.manifests.models.datetime", datetime=clock, UTC=UTC),
    ):
        clock.now.side_effect = NOW.astimezone
        page = (await client.get(f"/api/{name}/pages")).json()
    sections = [block for block in page["blocks"] if block["block"] == "section"]
    return sections[0]["blocks"], [
        section for section in sections if section["name"].startswith("next_")
    ]


async def test_needs_you_shows_the_picture_title_link_and_small_line(
    manifests, declared_services, druks_db
):
    """The lead has its list cell with the count of its contacts."""
    records = await load_records(manifests, druks_db, "desk_question", LEADS_TO_FOLLOW_UP)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    logo = await store_file("desk_question", "logo.png", "image/png")
    values = {"code": "desk", "company": "Desk", "stage": "new", "logo": logo}
    lead = await add_row(druks_db, records.Lead, values)
    await add_row(druks_db, records.Contact, {"name": "Bo", "_lead_id": lead})
    await seed_question(
        druks_db, "desk_question.follow_up", await druks_db.get(records.Lead, lead), ana
    )

    async with call_as(ana) as client:
        [table], _ = await read_overview(client, "desk_question")

    assert table["title"] == "Needs you"
    [row] = table["rows"]
    title, _, _, review = row["cells"]
    assert title["image"]["id"] == logo.id
    assert title["text"] == "Desk"
    assert title["link"]["subject"] == {
        "subjectApp": "desk_question",
        "subjectType": "lead",
        "subjectId": str(lead),
    }
    assert title["description"] == "New · Calls 1"
    assert review["link"] == title["link"]


async def test_a_failure_replaces_the_small_line_in_both_tables(
    manifests, declared_services, druks_db
):
    """Failed and the next follow-ups show the same text under the title."""
    records = await load_records(manifests, druks_db, "desk_failure", LEADS_TO_FOLLOW_UP)
    logo = await store_file("desk_failure", "logo.png", "image/png")
    values = {"code": "desk", "company": "Desk", "stage": "new", "logo": logo, "follow_up_at": NOW}
    lead = await add_row(druks_db, records.Lead, values)
    await seed_run(
        druks_db,
        kind="desk_failure.follow_up",
        subject=await druks_db.get(records.Lead, lead),
        state="failed",
        failure="No address.",
    )

    async with asgi_client(mount_app_files()) as client:
        [failed], [upcoming] = await read_overview(client, "desk_failure")

    assert failed["title"] == "Failed"
    assert [column["label"] for column in failed["columns"]] == ["", "Status", "Since", ""]
    title, status, _, _ = failed["rows"][0]["cells"]
    assert title["image"]["id"] == logo.id
    assert title["text"] == "Desk"
    assert title["link"]["subject"] == {
        "subjectApp": "desk_failure",
        "subjectType": "lead",
        "subjectId": str(lead),
    }
    assert title["description"] == "No address."
    assert status["status"]["state"] == "failed"
    [table] = upcoming["blocks"]
    _, next_title, state = table["rows"][0]["cells"]
    assert next_title == title
    assert state == status


async def test_overview_asks_about_the_contact_and_not_about_its_lead(
    manifests, declared_services, druks_db
):
    """The lead names its contact, but only the contact needs an answer."""
    app_file = (
        LEADS_TO_FOLLOW_UP
        + """
  - name: check_contact
    record: Contact
    steps: [{name: check, run: "true"}]
"""
    )
    records = await load_records(manifests, druks_db, "desk_contact", app_file)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    lead = await add_row(druks_db, records.Lead, {"code": "desk", "follow_up_at": NOW})
    contact = await add_row(druks_db, records.Contact, {"name": "Bo", "_lead_id": lead})
    await seed_question(
        druks_db, "desk_contact.check_contact", await druks_db.get(records.Contact, contact), ana
    )

    async with call_as(ana) as client:
        [questions], [upcoming] = await read_overview(client, "desk_contact")

    [question] = questions["rows"]
    assert question["cells"][0]["link"]["subject"] == {
        "subjectApp": "desk_contact",
        "subjectType": "contact",
        "subjectId": str(contact),
    }
    _, title, state = upcoming["blocks"][0]["rows"][0]["cells"]
    assert title["description"] == "“Bo” needs you"
    assert not state["status"]["state"]


async def test_the_next_five_follow_ups_start_now_and_link_to_the_calendar(
    manifests, declared_services, druks_db
):
    """Overview orders the next rows by time and groups them by local day."""
    app_file = LEADS_TO_FOLLOW_UP.replace(
        "choices: [new, answered]", "choices: [new, answered], status: true"
    )
    records = await load_records(manifests, druks_db, "desk_next", app_file)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    ana.timezone = "Asia/Tokyo"
    for hour in (5, 1, 4, 2, 0, 3):
        values = {
            "code": str(hour),
            "company": str(hour),
            "stage": "new",
            "follow_up_at": NOW + timedelta(hours=hour),
        }
        await add_row(druks_db, records.Lead, values)

    async with call_as(ana) as client:
        _, [section] = await read_overview(client, "desk_next")

    assert section["title"] == "Leads coming up"
    [table] = section["blocks"]
    [link] = section["controls"]
    assert [column["label"] for column in table["columns"]] == ["Follow up", "Lead", "Status"]
    assert [(row["cells"][0]["text"], row["cells"][1]["text"]) for row in table["rows"]] == [
        ("23:00", "0"),
        ("Tomorrow", "1"),
        ("01:00", "2"),
        ("02:00", "3"),
        ("03:00", "4"),
    ]
    first, second, *_ = table["rows"]
    assert (first["group"], second["group"]) == ("Today · Thu 31 Dec", "Tomorrow · Fri 1 Jan 2027")
    assert first["cells"][1]["description"] == "New · Calls 0"
    assert first["cells"][2]["default"] == "New"
    assert (link["label"], link["page"], link["arguments"]) == (
        "Open calendar",
        "list:lead",
        {"view": "calendar"},
    )


async def test_a_path_gives_a_lead_each_visible_time_from_now(
    manifests, declared_services, druks_db, monkeypatch
):
    """The lead is there once for each call from now that the caller sees."""
    app_file = LEADS_TO_FOLLOW_UP.replace("time: follow_up_at", "time: contacts.called_at")
    records = await load_records(manifests, druks_db, "desk_path", app_file)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    ana.timezone = "UTC"
    lead = await add_row(druks_db, records.Lead, {"code": "desk"})
    for hour in (-1, 3, 2, 1):
        values = {"name": str(hour), "called_at": NOW + timedelta(hours=hour), "_lead_id": lead}
        await add_row(druks_db, records.Contact, values)
    hidden = await add_row(
        druks_db, records.Contact, {"name": "Bo", "called_at": NOW, "_lead_id": lead}
    )
    hide_row(monkeypatch, records.Contact, hidden)

    async with call_as(ana) as client:
        _, [section] = await read_overview(client, "desk_path")

    assert section["title"] == "Leads coming up"
    [table] = section["blocks"]
    assert [row["cells"][0]["text"] for row in table["rows"]] == ["15:00", "16:00", "17:00"]
    assert {row["cells"][1]["link"]["subject"]["subjectId"] for row in table["rows"]} == {str(lead)}


async def test_overview_skips_past_rows_and_keeps_calendars_in_navigation_order(
    manifests, declared_services, druks_db
):
    """The contact table appears before the leads once a contact has a call due."""
    app_file = LEADS_TO_FOLLOW_UP.replace("[Lead, Contact]", "[Contact, Lead]").replace(
        "  - name: Contact", "  - name: Contact\n    views: [{calendar: {time: called_at}}]"
    )
    records = await load_records(manifests, druks_db, "desk_past", app_file)
    lead = await add_row(druks_db, records.Lead, {"code": "desk", "follow_up_at": NOW})
    await add_row(
        druks_db,
        records.Contact,
        {"name": "Ana", "called_at": NOW - timedelta(seconds=1), "_lead_id": lead},
    )

    async with asgi_client(mount_app_files()) as client:
        _, [section] = await read_overview(client, "desk_past")
        await add_row(druks_db, records.Contact, {"name": "Bo", "called_at": NOW, "_lead_id": lead})
        _, [contacts, leads] = await read_overview(client, "desk_past")

    assert section["title"] == "Leads coming up"
    assert [contacts["title"], leads["title"]] == ["Contacts coming up", "Leads coming up"]
    [table] = contacts["blocks"]
    assert [column["label"] for column in table["columns"]] == ["Call time", "Contact"]
    assert [row["cells"][1]["text"] for row in table["rows"]] == ["Bo"]


async def test_a_time_without_a_calendar_gives_no_next_table(
    manifests, declared_services, druks_db
):
    """Only the product list has a calendar. An item also has a review time."""
    tracker = COUNTED_ITEMS.replace(
        "  - name: Product", "  - name: Product\n    views: [{calendar: {time: review_at}}]"
    ).replace(
        "    fields:", "    fields:\n      - {name: review_at, type: time, editable: true}", 2
    )
    records = await load_records(
        manifests, druks_db, "tracker_next", tracker + "\nnavigation: [Product, Item]\n"
    )
    product = await add_row(druks_db, records.Product, {"name": "Desk", "review_at": NOW})
    await add_row(druks_db, records.Item, {"code": "A", "review_at": NOW, "_product_id": product})

    async with asgi_client(mount_app_files()) as client:
        _, [section] = await read_overview(client, "tracker_next")

    assert section["blocks"][0]["rows"][0]["cells"][1]["text"] == "Desk"
    assert section["controls"][0]["page"] == "list:product"


async def test_a_hidden_lead_is_in_no_overview_table(
    manifests, declared_services, druks_db, monkeypatch
):
    """A question, a failure and a follow-up cannot expose hidden leads."""
    records = await load_records(manifests, druks_db, "desk_private", LEADS_TO_FOLLOW_UP)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    for code in ("question", "failure"):
        lead = await add_row(druks_db, records.Lead, {"code": code, "follow_up_at": NOW})
        row = await druks_db.get(records.Lead, lead)
        if code == "question":
            await seed_question(druks_db, "desk_private.follow_up", row, ana)
        else:
            await seed_run(druks_db, kind="desk_private.follow_up", subject=row, state="failed")
    visible = await add_row(
        druks_db, records.Lead, {"code": "visible", "company": "visible", "follow_up_at": NOW}
    )
    monkeypatch.setattr(
        records.Lead, "is_visible_to", hybrid_method(lambda row, account: row.id == visible)
    )

    async with call_as(ana) as client:
        attention, [section] = await read_overview(client, "desk_private")

    assert [block["block"] for block in attention] == ["text"]
    assert section["title"] == "Leads coming up"
    assert [row["cells"][1]["text"] for row in section["blocks"][0]["rows"]] == ["visible"]


async def test_overview_reads_one_lead_and_many_with_the_same_number_of_queries(
    manifests, declared_services, druks_db
):
    """The pictures, counts and states of all leads need a fixed number of queries."""
    records = await load_records(manifests, druks_db, "desk_reads", LEADS_TO_FOLLOW_UP)
    logo = await store_file("desk_reads", "logo.png", "image/png")
    counts = []
    async with asgi_client(mount_app_files()) as client:
        for companies in (["One"], ["Two", "Three", "Four"]):
            for company in companies:
                values = {"code": company, "logo": logo, "follow_up_at": NOW}
                lead = await add_row(druks_db, records.Lead, values)
                await seed_run(
                    druks_db,
                    kind="desk_reads.follow_up",
                    subject=await druks_db.get(records.Lead, lead),
                    state="failed",
                    failure=f"No address for {company}.",
                )
            async with record_queries(druks_db) as queries:
                [failed], [upcoming] = await read_overview(client, "desk_reads")
            counts.append(len(queries))

    assert len(failed["rows"]) == len(upcoming["blocks"][0]["rows"]) == 4
    assert 0 < counts[0] == counts[1]
