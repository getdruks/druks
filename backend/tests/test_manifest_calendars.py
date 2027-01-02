from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from conftest import hide_row
from druks.accounts.models import Account
from druks.testing import asgi_client, seed_run
from test_manifest_apps import add_row, call_as, load_records, mount_app_files, seed_question

LEAD_CALENDAR = """
fields: [{name: leads, type: number, count: Lead}]
metrics: [leads]
records:
  - name: Lead
    description: Companies to call.
    views:
      - table: {}
      - calendar: {time: follow_up_at}
    fields:
      - {name: code, type: slug, key: true}
      - {name: company, title: true}
      - {name: follow_up_at, type: time}
      - {name: calls, type: Call, many: true}
  - name: Call
    fields:
      - {name: code, type: text, key: true, editable: true}
      - {name: called_at, type: time}
workflows:
  - name: follow_up
    record: Lead
    steps:
      - {name: read, run: "true"}
"""

FOLLOW_UP = datetime(2026, 12, 4, 10, tzinfo=UTC)


async def get_december_calendar(client, app):
    """The calendar block for December on the list of leads."""
    page = await client.get(f"/api/apps/{app}/pages/lead?view=calendar&month=2026-12-01")
    return page.json()["blocks"][-1]["blocks"][0]


async def test_the_first_view_opens_with_the_choices_in_file_order(
    manifests, declared_services, druks_db
):
    """The first view can be Calendar. List then takes the table address."""
    app_file = LEAD_CALENDAR.replace(
        "      - table: {}\n      - calendar: {time: follow_up_at}",
        "      - calendar: {time: follow_up_at}\n      - table: {}",
    )
    records = await load_records(manifests, druks_db, "lead_views", app_file)
    await add_row(druks_db, records.Lead, {"code": "acme"})
    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/lead_views/pages/lead")).json()
        listing = (await client.get("/api/apps/lead_views/pages/lead?view=table")).json()

    [switch] = page["filters"]
    assert (switch["field"], switch["name"], switch["value"]) == ("radio", "view", "")
    assert [(option["label"], option["value"]) for option in switch["options"]] == [
        ("Calendar", ""),
        ("List", "table"),
    ]
    assert page["blocks"][-1]["blocks"][0]["block"] == "calendar"
    assert listing["blocks"][-1]["blocks"][0]["block"] == "table"


async def test_the_calendar_keeps_the_header_add_action_and_metrics(
    manifests, declared_services, druks_db
):
    """The calendar replaces only the table."""
    records = await load_records(manifests, druks_db, "lead_header", LEAD_CALENDAR)
    await add_row(druks_db, records.Lead, {"code": "acme"})
    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/lead_header/pages/lead?view=calendar")).json()

    assert (page["title"], page["description"]) == ("Leads", "Companies to call.")
    [add] = page["controls"]
    assert add["operation"] == "add_lead"
    assert page["filters"][0]["value"] == "calendar"
    metrics, section = page["blocks"]
    assert metrics["block"] == "metrics"
    assert section["blocks"][0]["block"] == "calendar"


async def test_an_unknown_view_is_a_bad_page_parameter(manifests, declared_services, druks_db):
    """The page route refuses a view outside the choices of the record."""
    await load_records(manifests, druks_db, "lead_choice", LEAD_CALENDAR)
    async with asgi_client(mount_app_files()) as client:
        response = await client.get("/api/apps/lead_choice/pages/lead?view=unknown")

    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["query", "view"]


async def test_each_follow_up_has_the_title_and_link_of_its_lead(
    manifests, declared_services, druks_db
):
    """Two leads at one time each open their own page."""
    records = await load_records(manifests, druks_db, "lead_links", LEAD_CALENDAR)
    leads = {}
    for company in ["Acme", "Shop"]:
        values = {"code": company.lower(), "company": company, "follow_up_at": FOLLOW_UP}
        lead = await add_row(druks_db, records.Lead, values)
        leads[company] = {
            "subjectApp": "lead_links",
            "subjectType": "lead",
            "subjectId": str(lead),
        }

    async with asgi_client(mount_app_files()) as client:
        calendar = await get_december_calendar(client, "lead_links")

    assert {item["title"]: item["link"]["subject"] for item in calendar["items"]} == leads


async def test_a_lead_has_one_entry_per_visible_call(
    manifests, declared_services, druks_db, monkeypatch
):
    """Only calls the person can see supply times for the lead."""
    app_file = LEAD_CALENDAR.replace("time: follow_up_at", "time: calls.called_at")
    records = await load_records(manifests, druks_db, "lead_calls", app_file)
    lead = await add_row(druks_db, records.Lead, {"code": "acme", "company": "Acme"})
    for code, hour in [("A", 12), ("B", 10), ("C", 10)]:
        values = {"code": code, "called_at": FOLLOW_UP.replace(hour=hour), "_lead_id": lead}
        await add_row(druks_db, records.Call, values)
    hidden = await add_row(
        druks_db,
        records.Call,
        {"code": "D", "called_at": FOLLOW_UP.replace(hour=14), "_lead_id": lead},
    )
    hide_row(monkeypatch, records.Call, hidden)

    async with asgi_client(mount_app_files()) as client:
        calendar = await get_december_calendar(client, "lead_calls")

    assert [(item["title"], item["description"], item["when"]) for item in calendar["items"]] == [
        ("Acme", "B", "2026-12-04T10:00:00Z"),
        ("Acme", "C", "2026-12-04T10:00:00Z"),
        ("Acme", "A", "2026-12-04T12:00:00Z"),
    ]


async def test_the_calendar_ends_at_the_next_local_monday(manifests, declared_services, druks_db):
    """The last Sunday belongs to the grid. A lead one minute later does not."""
    records = await load_records(manifests, druks_db, "lead_weeks", LEAD_CALENDAR)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    ana.timezone = "Asia/Tokyo"
    monday = datetime(2027, 1, 3, 15, tzinfo=UTC)
    for code, follow_up_at in [("sunday", monday - timedelta(minutes=1)), ("monday", monday)]:
        await add_row(
            druks_db, records.Lead, {"code": code, "company": code, "follow_up_at": follow_up_at}
        )

    async with call_as(ana) as client:
        calendar = await get_december_calendar(client, "lead_weeks")

    assert [item["title"] for item in calendar["items"]] == ["sunday"]


async def test_the_address_selects_the_month_on_the_home_list(
    manifests, declared_services, druks_db
):
    """The home of an app with one list takes both parameters."""
    records = await load_records(manifests, druks_db, "lead_month", LEAD_CALENDAR)
    await add_row(druks_db, records.Lead, {"code": "acme"})
    async with asgi_client(mount_app_files()) as client:
        page = (
            await client.get("/api/apps/lead_month/pages?view=calendar&month=2027-02-01")
        ).json()

    assert page["blocks"][-1]["blocks"][0]["month"] == "2027-02-01"


async def test_no_month_opens_today_in_the_callers_time_zone(
    manifests, declared_services, druks_db
):
    """Tokyo has entered January while UTC still shows December."""
    records = await load_records(manifests, druks_db, "lead_today", LEAD_CALENDAR)
    await add_row(druks_db, records.Lead, {"code": "acme"})
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    ana.timezone = "Asia/Tokyo"
    # The page reads the account in its own session.
    await druks_db.flush()
    instant = datetime(2026, 12, 31, 16, tzinfo=UTC)
    async with call_as(ana) as client:
        with patch("druks.manifests.cells.datetime", wraps=datetime) as clock:
            clock.now.side_effect = instant.astimezone
            page = (await client.get("/api/apps/lead_today/pages/lead?view=calendar")).json()

    assert page["blocks"][-1]["blocks"][0]["month"] == "2027-01-01"


async def test_only_a_question_for_the_caller_says_needs_you(
    manifests, declared_services, druks_db
):
    """The warning belongs to the person who can answer."""
    records = await load_records(manifests, druks_db, "lead_questions", LEAD_CALENDAR)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    bo = await Account.get_or_create(druks_db, "bo@example.com")
    for code, approver in [("one", ana), ("two", bo)]:
        lead = await add_row(
            druks_db, records.Lead, {"code": code, "company": code, "follow_up_at": FOLLOW_UP}
        )
        row = await druks_db.get(records.Lead, lead)
        await seed_question(druks_db, "lead_questions.follow_up", row, approver)

    async with call_as(ana) as client:
        page = (
            await client.get("/api/apps/lead_questions/pages/lead?view=calendar&month=2026-12-01")
        ).json()

    assert page["questionCount"] == 1
    assert [block["block"] for block in page["blocks"]] == ["list", "metrics", "section"]
    calendar = page["blocks"][-1]["blocks"][0]

    statuses = {item["title"]: item["status"] for item in calendar["items"]}
    assert (statuses["one"]["label"], statuses["one"]["tone"]) == ("Needs you", "warning")
    assert statuses["two"]["label"] == "Waiting for bo"


async def test_a_failed_lead_says_failed(manifests, declared_services, druks_db):
    """A failure marks the entry as a problem."""
    records = await load_records(manifests, druks_db, "lead_problem", LEAD_CALENDAR)
    lead = await add_row(druks_db, records.Lead, {"code": "acme", "follow_up_at": FOLLOW_UP})
    row = await druks_db.get(records.Lead, lead)
    await seed_run(druks_db, kind="lead_problem.follow_up", subject=row, state="failed")

    async with asgi_client(mount_app_files()) as client:
        calendar = await get_december_calendar(client, "lead_problem")

    status = calendar["items"][0]["status"]
    assert (status["label"], status["tone"]) == ("Failed", "danger")


async def test_a_hidden_lead_has_no_entry(manifests, declared_services, druks_db, monkeypatch):
    """The calendar uses the access rule of the lead."""
    records = await load_records(manifests, druks_db, "private_lead", LEAD_CALENDAR)
    hidden = await add_row(druks_db, records.Lead, {"code": "acme", "follow_up_at": FOLLOW_UP})
    hide_row(monkeypatch, records.Lead, hidden)

    async with asgi_client(mount_app_files()) as client:
        calendar = await get_december_calendar(client, "private_lead")

    assert calendar["block"] == "empty_state"


async def test_a_calendar_alone_has_no_switch(manifests, declared_services, druks_db):
    """A record with one view opens it without a filter."""
    app_file = LEAD_CALENDAR.replace("      - table: {}\n", "")
    records = await load_records(manifests, druks_db, "only_calendar", app_file)
    await add_row(druks_db, records.Lead, {"code": "acme"})
    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/only_calendar/pages/lead")).json()

    assert page["filters"] == []
    assert page["blocks"][-1]["blocks"][0]["block"] == "calendar"


async def test_an_empty_month_offers_the_later_of_two_equally_near_months(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "lead_dates", LEAD_CALENDAR)
    for code, when in [
        ("before", FOLLOW_UP.replace(month=11)),
        ("after", FOLLOW_UP.replace(year=2027, month=1)),
        ("unknown", None),
    ]:
        await add_row(druks_db, records.Lead, {"code": code, "company": code, "follow_up_at": when})

    async with asgi_client(mount_app_files()) as client:
        page = (
            await client.get("/api/apps/lead_dates/pages/lead?view=calendar&month=2026-12-01")
        ).json()

    assert page["calendarOptions"]["nearest"] == "2027-01-01"
    [note] = page["missingValues"]
    assert note["message"] == "“Follow up at” is not set on 1 Lead:"
    assert note["rows"][0]["text"] == "unknown"


async def test_a_calendar_names_the_owner_without_a_call(manifests, declared_services, druks_db):
    app_file = LEAD_CALENDAR.replace("time: follow_up_at", "time: calls.called_at").replace(
        ", editable: true", ""
    )
    records = await load_records(manifests, druks_db, "no_calls", app_file)
    await add_row(druks_db, records.Lead, {"code": "empty", "company": "Empty"})
    lead = await add_row(druks_db, records.Lead, {"code": "acme", "company": "Acme"})
    await add_row(druks_db, records.Call, {"code": "A", "called_at": FOLLOW_UP, "_lead_id": lead})
    async with asgi_client(mount_app_files()) as client:
        response = await client.get("/api/apps/no_calls/pages/lead?view=calendar&month=2026-12-01")
    assert response.status_code == 200
    [note] = response.json()["missingValues"]
    assert note["rows"][0]["text"] == "Empty"


async def test_a_choice_takes_its_colour_from_its_place_in_the_file(
    manifests, declared_services, druks_db
):
    """A word such as "lost" or "won" gets no colour of its own."""
    stage = "      - {name: stage, status: true, choices: [lost, new, won, open, paid]}\n"
    app_file = LEAD_CALENDAR.replace(
        "      - {name: company, title: true}\n", "      - {name: company, title: true}\n" + stage
    )
    records = await load_records(manifests, druks_db, "lead_stages", app_file)
    await add_row(druks_db, records.Lead, {"code": "acme", "follow_up_at": FOLLOW_UP})

    async with asgi_client(mount_app_files()) as client:
        page = (
            await client.get("/api/apps/lead_stages/pages/lead?view=calendar&month=2026-12-01")
        ).json()

    assert page["calendarOptions"]["choices"] == {
        "Lost": 1,
        "New": 3,
        "Won": 5,
        "Open": 7,
        "Paid": 1,
    }
