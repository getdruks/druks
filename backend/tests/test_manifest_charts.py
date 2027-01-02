from datetime import UTC, datetime
from unittest.mock import patch

import pytest
from conftest import hide_row
from druks.accounts.models import Account
from druks.manifests.check import check_manifests
from druks.manifests.exceptions import ManifestError
from druks.testing import asgi_client
from test_manifest_apps import APP_FILE, add_row, call_as, load_records, mount_app_files, read_cells
from test_manifest_counts import COUNTED_LEADS

CHARTED_READINGS = """
records:
  - name: Product
    fields:
      - {name: name, type: text, key: true, editable: true}
      - {name: readings, type: Reading, many: true}
  - name: Reading
    views:
      - chart: {kind: line, categories: hour, series: [stars, forks]}
      - table: {group: period, sort: [-stars]}
    columns: [code, stars]
    fields:
      - {name: code, type: text, key: true}
      - {name: period, choices: [morning, evening]}
      - {name: hour, type: number, label: Hours since release}
      - {name: read_at, type: time}
      - {name: stars, type: number, label: Total stars}
      - {name: forks, type: number}
"""

READINGS = CHARTED_READINGS.replace("key: true}", "key: true, editable: true}")
READINGS += "navigation: [Product, Reading]\n"


async def test_a_list_chart_orders_each_point_by_category(manifests, declared_services, druks_db):
    """Equal categories combine both readings and each series keeps its field label."""
    tracker = READINGS.replace("    views:", "    views:\n      - calendar: {time: read_at}")
    records = await load_records(manifests, druks_db, "reading_points", tracker)
    for code, hour, stars, forks in [("A", 12, 9, 3), ("B", 2, 4, 0), ("C", 2, 6, 1)]:
        values = {"code": code, "hour": hour, "stars": stars, "forks": forks}
        await add_row(druks_db, records.Reading, values)

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/reading_points/pages/reading?view=chart")).json()

    [chart] = page["blocks"][0]["blocks"]
    assert page["filters"][0]["value"] == "chart"
    assert (chart["block"], chart["kind"]) == ("chart", "line")
    assert chart["categoryLabel"] == "Hours since release"
    assert chart["categories"] == ["2", "12"]
    assert page["chartOptions"]["range"] == "3 Readings added up"
    assert chart["series"] == [
        {"label": "Total stars", "points": [10, 9]},
        {"label": "Forks", "points": [1, 3]},
    ]


async def test_a_chart_links_the_category_to_its_row(manifests, declared_services, druks_db):
    app_file = READINGS.replace("categories: hour", "categories: product").replace(
        "      - {name: period,", "      - {name: product, type: Product}\n      - {name: period,"
    )
    records = await load_records(manifests, druks_db, "by_product", app_file)
    product = await add_row(druks_db, records.Product, {"name": "Desk"})
    await add_row(druks_db, records.Reading, {"code": "A", "product": product, "stars": 2})
    await add_row(druks_db, records.Reading, {"code": "B", "stars": 5})

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/by_product/pages/reading")).json()

    [chart] = page["blocks"][0]["blocks"]
    assert chart["categories"] == ["Desk", "No Product"]
    link, absent = page["chartOptions"]["links"]
    assert link["subject"]["subjectId"] == str(product)
    assert not absent


async def test_a_counted_field_gives_one_point_per_lead(manifests, declared_services, druks_db):
    """The chart uses the sum of the minutes on each lead's calls."""
    app_file = COUNTED_LEADS.replace(
        "  - name: Lead",
        "  - name: Lead\n    views: [{chart: {kind: bar, categories: company, series: [minutes]}}]",
    )
    records = await load_records(manifests, druks_db, "lead_minutes", app_file)
    for company, calls in [("Shop", [5]), ("Acme", [7, 3])]:
        lead = await add_row(druks_db, records.Lead, {"company": company})
        for minutes in calls:
            values = {"code": str(minutes), "_lead_id": lead, "minutes": minutes}
            await add_row(druks_db, records.Contact, values)

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/lead_minutes/pages/lead")).json()

    [chart] = page["blocks"][-1]["blocks"]
    assert chart["categories"] == ["Acme", "Shop"]
    assert chart["series"] == [{"label": "Minutes", "points": [10, 5]}]


async def test_the_chart_title_names_the_series_and_the_category(
    manifests, declared_services, druks_db
):
    """The first series starts the sentence."""
    records = await load_records(manifests, druks_db, "reading_title", READINGS)
    await add_row(druks_db, records.Reading, {"code": "A", "hour": 1, "stars": 4, "forks": 2})
    path = "/api/apps/reading_title/pages/reading"
    async with asgi_client(mount_app_files()) as client:
        [two_series] = (await client.get(path)).json()["blocks"][0]["blocks"]

    app_file = READINGS.replace("series: [stars, forks]", "series: [stars]")
    await load_records(manifests, druks_db, "reading_title", app_file)
    async with asgi_client(mount_app_files()) as client:
        [one_series] = (await client.get(path)).json()["blocks"][0]["blocks"]

    assert (one_series["title"], two_series["title"]) == (
        "Total stars by Hours since release",
        "Total stars and Forks by Hours since release",
    )


async def test_a_list_chart_shows_the_last_100_readings(manifests, declared_services, druks_db):
    """A chart over time leaves out its oldest point first."""
    records = await load_records(manifests, druks_db, "reading_limit", READINGS)
    for hour in range(101):
        values = {"code": str(hour), "hour": hour, "stars": hour, "forks": 0}
        await add_row(druks_db, records.Reading, values)

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/reading_limit/pages/reading")).json()

    [chart] = page["blocks"][0]["blocks"]
    assert chart["categories"] == [str(hour) for hour in range(1, 101)]
    assert page["chartOptions"]["range"] == "Last 100 of 101 Readings"


async def test_a_chart_of_names_keeps_its_first_100_categories(
    manifests, declared_services, druks_db
):
    """Bars run highest first, so the cut leaves out the lowest. The database adds up
    the rows of a category, and the notice names eight of the rows with no number."""
    tracker = READINGS.replace(
        "kind: line, categories: hour, series: [stars, forks]",
        "kind: bar, categories: period, series: [stars]",
    ).replace("{name: period, choices: [morning, evening]}", "{name: period, type: text}")
    tracker = tracker.replace("group: period, ", "")
    records = await load_records(manifests, druks_db, "reading_names", tracker)
    for number in range(101):
        for half in ("a", "b"):
            values = {"code": f"{number}{half}", "period": f"p{number}x", "stars": number}
            await add_row(druks_db, records.Reading, values)
    for number in range(9):
        await add_row(druks_db, records.Reading, {"code": f"none {number}", "period": "p0x"})

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/reading_names/pages/reading")).json()

    [chart] = page["blocks"][0]["blocks"]
    assert chart["categories"] == [f"p{number}x" for number in range(100, 0, -1)]
    assert chart["series"][0]["points"][:2] == [200, 198]
    assert page["chartOptions"]["range"] == "211 Readings added up · First 100 of 101 categories"
    [missing] = page["missingValues"]
    assert missing["message"] == "“Total stars” is not set on 9 Readings:"
    assert len(missing["rows"]) == 8 and missing["total"] == 9


async def test_codes_with_one_start_run_by_their_number(manifests, declared_services, druks_db):
    """A text category of codes is an ordered axis: "W2" comes before "W10", and the
    chart keeps the last 100."""
    tracker = READINGS.replace(
        "kind: line, categories: hour, series: [stars, forks]",
        "kind: line, categories: period, series: [stars]",
    ).replace("{name: period, choices: [morning, evening]}", "{name: period, type: text}")
    tracker = tracker.replace("group: period, ", "")
    records = await load_records(manifests, druks_db, "reading_codes", tracker)
    for number in range(1, 103):
        values = {"code": str(number), "period": f"W{number}", "stars": number}
        await add_row(druks_db, records.Reading, values)
    await add_row(druks_db, records.Reading, {"code": "none", "stars": 5})

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/reading_codes/pages/reading")).json()

    [chart] = page["blocks"][0]["blocks"]
    assert chart["categories"] == [f"W{number}" for number in range(3, 103)]
    assert page["chartOptions"]["range"] == "W3 to W102 · Last 100 of 102 Readings"
    [missing] = page["missingValues"]
    assert missing["message"] == "“Period” is not set on 1 Reading:"


async def test_a_number_below_one_hundredth_is_not_named_zero(
    manifests, declared_services, druks_db
):
    tracker = await load_records(manifests, druks_db, "tiny_hours", READINGS)
    for code, hour in [("A", 0), ("B", 0.0000001)]:
        await add_row(druks_db, tracker.Reading, {"code": code, "hour": hour, "stars": 1})
    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/tiny_hours/pages/reading")).json()
    assert page["blocks"][0]["blocks"][0]["categories"] == ["0", "0.0000001"]


async def test_a_missing_hour_keeps_the_row_link_outside_the_range(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "missing_hours", READINGS)
    for code, hour, stars in [("A", None, 42), ("B", None, 3), ("C", 0, 0)]:
        await add_row(druks_db, records.Reading, {"code": code, "hour": hour, "stars": stars})
    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/missing_hours/pages/reading")).json()
    assert page["chartOptions"]["range"] == ""
    assert page["blocks"][0]["blocks"][0]["categories"] == ["0"]
    assert {row["text"] for row in page["missingValues"][0]["rows"]} == {"A", "B"}


async def test_a_pie_keeps_zero_and_marks_an_absent_reading(manifests, declared_services, druks_db):
    """A zero is a share. A missing number is a gap."""
    tracker = READINGS.replace(
        "kind: line, categories: hour, series: [stars, forks]",
        "kind: pie, categories: code, series: [stars]",
    )
    records = await load_records(manifests, druks_db, "reading_shares", tracker)
    for code, stars in [("A", 3), ("B", 0), ("C", None)]:
        await add_row(druks_db, records.Reading, {"code": code, "stars": stars})

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/reading_shares/pages/reading")).json()

    [chart] = page["blocks"][0]["blocks"]
    assert chart["categories"] == ["A", "B", "C"]
    assert chart["series"] == [{"label": "Total stars", "points": [3, 0, None]}]
    assert page["missingValues"][0]["rows"][0]["text"] == "C"


async def test_a_time_category_shows_the_callers_day_and_time(
    manifests, declared_services, druks_db
):
    """The reading falls on the next day in Tokyo."""
    tracker = READINGS.replace("categories: hour", "categories: read_at")
    records = await load_records(manifests, druks_db, "reading_times", tracker)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    ana.timezone = "Asia/Tokyo"
    values = {
        "code": "A",
        "read_at": datetime(2026, 12, 31, 16, 5, tzinfo=UTC),
        "stars": 1,
        "forks": 0,
    }
    await add_row(druks_db, records.Reading, values)

    with patch("druks.core.utils.time.datetime") as clock:
        clock.now.return_value = datetime(2027, 1, 1, tzinfo=UTC)
        async with call_as(ana) as client:
            page = (await client.get("/api/apps/reading_times/pages/reading")).json()

    assert page["blocks"][0]["blocks"][0]["categories"] == ["1 Jan, 01:05"]


async def test_a_hidden_reading_gives_no_point(manifests, declared_services, druks_db, monkeypatch):
    """The chart uses the access rule of the reading."""
    records = await load_records(manifests, druks_db, "reading_access", READINGS)
    for hour in (1, 2):
        values = {"code": str(hour), "hour": hour, "stars": hour, "forks": 0}
        hidden = await add_row(druks_db, records.Reading, values)
    hide_row(monkeypatch, records.Reading, hidden)

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/reading_access/pages/reading")).json()

    [chart] = page["blocks"][0]["blocks"]
    assert chart["categories"] == ["1"]
    assert chart["series"][0]["points"] == [1]


async def test_a_tab_charts_only_the_readings_of_its_product(
    manifests, declared_services, druks_db
):
    """The tab counts even a reading that lacks a number for one series."""
    records = await load_records(manifests, druks_db, "product_chart", CHARTED_READINGS)
    product = await add_row(druks_db, records.Product, {"name": "Desk"})
    other_product = await add_row(druks_db, records.Product, {"name": "Shelf"})
    for owner, hour, forks in [(other_product, 1, 3), (product, 2, None), (product, 3, 5)]:
        values = {"_product_id": owner, "code": str(hour), "hour": hour, "stars": 8, "forks": forks}
        await add_row(druks_db, records.Reading, values)

    async with asgi_client(mount_app_files()) as client:
        page = (
            await client.get(f"/api/apps/product_chart/pages/product/{product}/readings")
        ).json()

    [chart] = page["blocks"][0]["blocks"]
    assert chart["categories"] == ["2", "3"]
    assert [series["points"] for series in chart["series"]] == [[8, 8], [None, 5]]
    assert page["tabCounts"] == {"product.readings": 2}


async def test_a_tab_with_no_point_shows_the_empty_state_of_its_table(
    manifests, declared_services, druks_db
):
    """The words name the list of the product, as the table of the tab does."""
    records = await load_records(manifests, druks_db, "product_no_chart", CHARTED_READINGS)
    product = await add_row(druks_db, records.Product, {"name": "Desk"})

    async with asgi_client(mount_app_files()) as client:
        path = f"/api/apps/product_no_chart/pages/product/{product}/readings"
        empty = (await client.get(path)).json()["blocks"][0]["blocks"][0]
        table = (await client.get(f"{path}?view=table")).json()["blocks"][0]["blocks"][0]

    assert (empty["block"], empty["title"]) == ("empty_state", "No Readings yet")
    assert table["title"] == empty["title"]


async def test_the_tab_switch_opens_the_grouped_and_sorted_table(
    manifests, declared_services, druks_db
):
    """List keeps the detail of a reading with no page."""
    records = await load_records(manifests, druks_db, "product_views", CHARTED_READINGS)
    product = await add_row(druks_db, records.Product, {"name": "Desk"})
    for code, period, stars in [("A", "evening", 9), ("B", "morning", 2), ("C", "morning", 5)]:
        values = {
            "_product_id": product,
            "code": code,
            "period": period,
            "stars": stars,
            "forks": 1,
        }
        await add_row(druks_db, records.Reading, values)

    async with asgi_client(mount_app_files()) as client:
        path = f"/api/apps/product_views/pages/product/{product}/readings?view=table"
        page = (await client.get(path)).json()

    [switch] = page["filters"]
    assert (switch["field"], switch["name"], switch["value"]) == ("radio", "view", "table")
    assert [(option["label"], option["value"]) for option in switch["options"]] == [
        ("Chart", ""),
        ("List", "table"),
    ]
    [table] = page["blocks"][0]["blocks"]
    assert page["listLayout"] == "sheet"
    assert [row[:2] for row in read_cells(table)] == [["C", 5], ["B", 2], ["A", 9]]
    assert all(not row["group"] for row in table["rows"])
    assert read_cells(table)[0][-1] == 1


async def test_a_tab_without_views_lists_visible_rows_newest_first(
    manifests, declared_services, druks_db, monkeypatch
):
    """The default table shows and counts only the calls the caller can see."""
    records = await load_records(manifests, druks_db, "lead_calls_tab", COUNTED_LEADS)
    lead = await add_row(druks_db, records.Lead, {"company": "Acme"})
    first, hidden, last = [
        await add_row(druks_db, records.Contact, {"_lead_id": lead, "code": code, "minutes": 5})
        for code in ("Z", "B", "A")
    ]
    hide_row(monkeypatch, records.Contact, hidden)

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get(f"/api/apps/lead_calls_tab/pages/lead/{lead}/calls")).json()

    [table] = page["blocks"][0]["blocks"]
    assert page["filters"] == []
    assert page["tabCounts"] == {"lead.calls": 2}
    assert not table["title"]
    assert read_cells(table) == [[("A", str(last)), 5], [("Z", str(first)), 5]]


@pytest.mark.parametrize(
    ("chart", "reason"),
    [
        ("kind: line, categories: company", "series: Field required"),
        (
            "kind: bar, categories: city, series: [company]",
            "series.0: 'company' gives no single number",
        ),
        (
            "kind: area, categories: calls, series: [minutes]",
            "categories: 'calls' gives no single category",
        ),
        (
            "kind: bar, categories: notes, series: [minutes]",
            "categories: 'notes' gives no single category. Name a field that holds one text, "
            "number, time, user or linked row. A markdown field gives no category.",
        ),
        (
            "kind: pie, categories: city, series: [minutes, minutes]",
            "series: A pie takes one series",
        ),
        (
            "kind: bar, categories: city, series: [minutes, minutes]",
            "series.1: 'minutes' occurs twice in series. Name it once.",
        ),
        ("kind: dots, categories: city, series: [minutes]", "kind: Input should be 'line'"),
    ],
)
def test_the_check_refuses_an_invalid_chart(tmp_path, chart, reason):
    """The refusal identifies the chart key that needs a change."""
    app_file = COUNTED_LEADS.replace(
        "  - name: Lead\n    fields:",
        f"  - name: Lead\n    views:\n      - chart: {{{chart}}}\n"
        "    fields:\n      - {name: notes, type: markdown}",
    )
    path = tmp_path / "desk.yaml"
    path.write_text(APP_FILE.replace("peer_tracker", "desk") + app_file)

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    assert f"records.0.views.0.chart.{reason}" in str(refused.value)
