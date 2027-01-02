from datetime import UTC, datetime, timedelta

import pytest
import yaml
from conftest import record_queries
from druks.accounts.models import Account
from druks.manifests.check import check_manifests
from druks.manifests.exceptions import ManifestError
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.testing import asgi_client
from test_manifest_apps import (
    RECORDS,
    add_row,
    blocks_of,
    call_as,
    load_records,
    mount_app_files,
    read_cells,
    read_columns,
    read_row_form,
    read_table,
)

COUNTED_ITEMS = """
records:
  - name: Product
    columns: [name, items, open_items]
    fields:
      - {name: name, type: text, key: true, editable: true}
      - {name: team, type: text}
      - {name: roadmap, type: Item, many: true}
      - {name: items, type: number, count: roadmap}
      - {name: open_items, type: number, count: roadmap, where: {state: open}}
  - name: Item
    fields:
      - {name: code, type: text, key: true}
      - {name: state, choices: [open, closed]}
      - {name: estimates, type: Estimate, many: true}
  - name: Estimate
    fields:
      - {name: day, type: text, key: true}
      - {name: points, type: number}
"""

COUNTED_LEADS = """
fields:
  - {name: leads, type: number, label: All leads, count: Lead}
  - {name: cities, type: number, count: Lead.city}
  - {name: new_leads, type: number, count: Lead, where: {stage: new}, days: 7}
metrics:
  - leads
  - {field: new_leads, label: New in 7 days, description: "Across {{ app.cities }} cities"}
records:
  - name: Lead
    fields:
      - {name: company, type: text, key: true}
      - {name: city, type: text}
      - {name: stage, choices: [new, answered], editable: true}
      - {name: calls, type: Contact, many: true}
      - {name: minutes, type: number, sum: calls.minutes, days: 7}
  - name: Contact
    fields:
      - {name: code, type: text, key: true, editable: true}
      - {name: minutes, type: number}
navigation: [Lead, Contact]
workflows:
  - name: follow_up
    record: Lead
    steps:
      - {name: read, run: "true"}
"""


async def test_the_app_metrics_come_first_and_the_rest_of_the_list_page_stays(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "plain_list", RECORDS)
    await add_row(druks_db, records.Peer, {"repo": "team/desk"})
    async with asgi_client(mount_app_files()) as client:
        plain = (await client.get("/api/apps/plain_list/pages/peer")).json()

    metrics = """
fields: [{name: peers, type: number, count: Peer}]
metrics: [peers]
"""
    await load_records(manifests, druks_db, "plain_list", RECORDS + metrics)
    async with asgi_client(mount_app_files()) as client:
        counted = (await client.get("/api/apps/plain_list/pages/peer")).json()

    assert counted["blocks"].pop(0)["block"] == "metrics"
    # No stream reports a number of the app, so the shell reads this page with the dock.
    assert counted.pop("isRefreshedWithDock") is True
    assert counted == plain


async def test_the_list_counts_each_roadmap_and_its_open_items(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "roadmap_counts", COUNTED_ITEMS)
    first = await add_row(druks_db, records.Product, {"name": "First"})
    second = await add_row(druks_db, records.Product, {"name": "Second"})
    for code, state in [("a", "open"), ("b", "closed"), ("c", "open")]:
        await add_row(druks_db, records.Item, {"code": code, "state": state, "_product_id": first})

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/roadmap_counts/pages/product")).json()

    assert read_table(page, "product") == (
        ["Name", "Items", "Open items"],
        [
            [("Second", "product", str(second)), 0, 0],
            [("First", "product", str(first)), 3, 2],
        ],
    )


async def test_one_query_counts_both_columns_for_all_rows(manifests, declared_services, druks_db):
    records = await load_records(manifests, druks_db, "count_queries", COUNTED_ITEMS)
    for name in ("One", "Two", "Three"):
        owner = await add_row(druks_db, records.Product, {"name": name})
        await add_row(druks_db, records.Item, {"_product_id": owner, "code": "a", "state": "open"})

    async with asgi_client(mount_app_files()) as client, record_queries(druks_db) as queries:
        page = (await client.get("/api/apps/count_queries/pages/product")).json()

    _, rows = read_table(page, "product")
    assert [row[1:] for row in rows] == [[1, 1], [1, 1], [1, 1]]
    assert len([query for query in queries if "count_queries_item" in query]) == 1


async def test_numbers_follow_two_lists_and_count_over_another_count(
    manifests, declared_services, druks_db
):
    tracker = COUNTED_ITEMS.replace(
        "name, items, open_items", "name, total, highest, middle, typical"
    ).replace(
        "  - name: Item",
        """      - {name: total, type: number, sum: roadmap.estimates.points}
      - {name: highest, type: number, max: roadmap.estimates.points}
      - {name: middle, type: number, median: roadmap.estimates.points}
      - name: typical
        type: number
        median: Product.highest
        where: {team: "{{ record.team }}"}
  - name: Item""",
    )
    records = await load_records(manifests, druks_db, "estimates", tracker)
    for name, team, estimates in [
        ("One", "a", [[1, 4], [5, 12]]),
        ("Two", "a", [[8]]),
        ("Three", "b", [[0]]),
        ("Four", "c", []),
    ]:
        product = await add_row(druks_db, records.Product, {"name": name, "team": team})
        for index, values in enumerate(estimates):
            item = await add_row(
                druks_db, records.Item, {"_product_id": product, "code": str(index)}
            )
            for day, points in enumerate(values):
                await add_row(
                    druks_db,
                    records.Estimate,
                    {"_item_id": item, "day": str(day), "points": points},
                )

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/estimates/pages/product")).json()

    _, rows = read_table(page, "product")
    assert {key[0]: numbers for key, *numbers in rows} == {
        "One": [22, 12, 4.5, 10],
        "Two": [8, 8, 8, 10],
        "Three": [0, 0, 0, 0],
        "Four": ["", "", "", ""],
    }


async def test_a_filter_reads_a_counted_field_of_the_row(manifests, declared_services, druks_db):
    tracker = COUNTED_ITEMS.replace("name, items, open_items", "name, matching").replace(
        "  - name: Item",
        """      - name: matching
        type: number
        count: Estimate
        where: {points: "{{ record.open_items }}"}
  - name: Item""",
    )
    records = await load_records(manifests, druks_db, "count_text", tracker)
    product = await add_row(druks_db, records.Product, {"name": "One"})
    item = await add_row(
        druks_db, records.Item, {"code": "a", "_product_id": product, "state": "open"}
    )
    for day, points in [("a", 1), ("b", 1), ("c", 2)]:
        await add_row(druks_db, records.Estimate, {"day": day, "points": points, "_item_id": item})

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/count_text/pages/product")).json()

    _, [row] = read_table(page, "product")
    assert row[1] == 2


async def test_a_link_matches_one_row_or_any_row_in_the_list(
    manifests, declared_services, druks_db
):
    tracker = (
        COUNTED_ITEMS.replace(
            "name, items, open_items", "name, votes, first_votes, other_votes"
        ).replace(
            "  - name: Item",
            """      - {name: first, type: Item}
      - {name: votes, type: number, count: Vote, where: {item: "{{ record.roadmap }}"}}
      - {name: first_votes, type: number, count: Vote, where: {item: "{{ record.first }}"}}
      - {name: other_votes, type: number, count: Vote, where: {item: missing}}
  - name: Item""",
        )
        + """
  - name: Vote
    fields:
      - {name: item, type: Item}
"""
    )
    records = await load_records(manifests, druks_db, "item_votes", tracker)
    first = await add_row(druks_db, records.Item, {"code": "a"})
    product = await add_row(druks_db, records.Product, {"name": "One", "first": first})
    for code in ("b", "c"):
        item = await add_row(druks_db, records.Item, {"code": code, "_product_id": product})
        await add_row(druks_db, records.Vote, {"item": item})
    await add_row(druks_db, records.Vote, {"item": first})

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/item_votes/pages/product")).json()

    _, [row] = read_table(page, "product")
    assert row[1:] == [2, 1, 0]


async def test_a_page_with_a_count_over_another_record_reads_again_with_the_dock(
    manifests, declared_services, druks_db
):
    """A vote changes the number of an item, and no stream of the items reports it."""
    app_file = """
records:
  - name: Product
    fields:
      - {name: name, type: text, key: true, editable: true}
      - {name: roadmap, type: Item, many: true}
  - name: Item
    fields:
      - {name: code, type: text, key: true, editable: true}
      - {name: votes, type: number, count: Vote, where: {item: "{{ record.code }}"}}
  - name: Vote
    fields:
      - {name: person, type: text, key: true}
      - {name: item, type: text}
navigation: [Product, Item]
"""
    records = await load_records(manifests, druks_db, "vote_changes", app_file)
    product = await add_row(druks_db, records.Product, {"name": "Desk"})
    item = await add_row(druks_db, records.Item, {"code": "a", "_product_id": product})

    async with asgi_client(mount_app_files()) as client:
        for path in ("item", f"item/{item}", f"product/{product}/roadmap"):
            page = (await client.get(f"/api/apps/vote_changes/pages/{path}")).json()
            assert page["isRefreshedWithDock"] is True
        # The inline list shows the counted votes too.
        row = (await client.get(f"/api/apps/vote_changes/pages/product/{product}")).json()
        assert row["isRefreshedWithDock"]
        page = (await client.get("/api/apps/vote_changes/pages/product")).json()
        assert "isRefreshedWithDock" not in page


async def test_days_uses_the_save_time_of_the_last_record_even_without_a_page(
    manifests, declared_services, druks_db
):
    app_file = COUNTED_LEADS.replace("navigation: [Lead, Contact]", "").replace(
        "key: true, editable: true", "key: true"
    )
    records = await load_records(manifests, druks_db, "recent_calls", app_file)
    lead = await add_row(druks_db, records.Lead, {"company": "One"})
    for age in (2, 6, 8):
        await add_row(
            druks_db,
            records.Contact,
            {
                "_lead_id": lead,
                "code": str(age),
                "minutes": age,
                "created_at": datetime.now(UTC) - timedelta(days=age),
            },
        )

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/recent_calls/pages/lead")).json()

    _, listing = page["blocks"]
    [table] = listing["blocks"]
    [row] = read_cells(table)
    assert row[-1] == 8


async def test_overview_and_each_list_start_with_the_app_numbers(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "desk_numbers", COUNTED_LEADS)
    for company, city, stage, age in [
        ("One", "Rome", "new", 1),
        ("Two", "Rome", "answered", 2),
        ("Three", "Lima", "new", 9),
    ]:
        await add_row(
            druks_db,
            records.Lead,
            {
                "company": company,
                "city": city,
                "stage": stage,
                "created_at": datetime.now(UTC) - timedelta(days=age),
            },
        )

    async with asgi_client(mount_app_files()) as client:
        for path in ("", "/lead", "/contact"):
            page = (await client.get(f"/api/apps/desk_numbers/pages{path}")).json()
            metrics = next(blocks_of(page, "metrics"))
            assert metrics["block"] == "metrics"
            assert [
                (metric["label"], metric["value"]["number"], metric["description"])
                for metric in metrics["metrics"]
            ] == [("All leads", 3, ""), ("New in 7 days", 1, "Across 2 cities")]


async def test_the_app_metrics_count_over_each_leads_total_and_leave_missing_numbers_empty(
    manifests, declared_services, druks_db
):
    app_file = """
fields:
  - {name: total, type: number, sum: Contact.minutes}
  - {name: longest, type: number, max: Lead.minutes}
  - {name: middle, type: number, median: Lead.minutes}
metrics: [total, longest, middle]
records:
""" + COUNTED_LEADS.partition("records:\n")[2]
    records = await load_records(manifests, druks_db, "call_totals", app_file)
    async with asgi_client(mount_app_files()) as client:
        empty = (await client.get("/api/apps/call_totals/pages")).json()
        for company, calls in [("One", [7, 9]), ("Two", [1]), ("Three", [])]:
            lead = await add_row(druks_db, records.Lead, {"company": company})
            for minutes in calls:
                await add_row(
                    druks_db,
                    records.Contact,
                    {"_lead_id": lead, "code": str(minutes), "minutes": minutes},
                )
        page = (await client.get("/api/apps/call_totals/pages")).json()

    assert not list(blocks_of(empty, "metrics"))
    assert [entry["value"]["number"] for entry in next(blocks_of(page, "metrics"))["metrics"]] == [
        17,
        16,
        8.5,
    ]


async def test_the_line_under_a_number_is_empty_while_its_template_has_no_number(
    manifests, declared_services, druks_db
):
    app_file = """
fields:
  - {name: total, type: number, sum: Contact.minutes}
  - {name: longest, type: number, max: Contact.minutes}
metrics:
  - field: total
    description: "{{ (app.total / app.longest) | round(1) }} times the longest call"
records:
""" + COUNTED_LEADS.partition("records:\n")[2]
    records = await load_records(manifests, druks_db, "call_lines", app_file)
    async with asgi_client(mount_app_files()) as client:
        empty = (await client.get("/api/apps/call_lines/pages")).json()
        lead = await add_row(druks_db, records.Lead, {"company": "One"})
        for minutes in (6, 4):
            await add_row(
                druks_db,
                records.Contact,
                {"_lead_id": lead, "code": str(minutes), "minutes": minutes},
            )
        page = (await client.get("/api/apps/call_lines/pages")).json()

    assert not list(blocks_of(empty, "metrics"))
    [number] = next(blocks_of(page, "metrics"))["metrics"]
    assert number["description"] == "1.7 times the longest call"


async def test_the_row_shows_the_number_as_a_fact_and_the_add_omits_it(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "desk_facts", COUNTED_LEADS)
    lead = await add_row(druks_db, records.Lead, {"company": "One"})
    await add_row(druks_db, records.Contact, {"_lead_id": lead, "code": "a", "minutes": 12})

    async with asgi_client(mount_app_files()) as client:
        row = (await client.get(f"/api/apps/desk_facts/pages/lead/{lead}")).json()
        listing = (await client.get("/api/apps/desk_facts/pages/lead")).json()

    _, inputs = read_row_form(row)
    minutes = next(fact for fact in row["editAside"][0]["facts"] if fact["label"] == "Minutes")
    assert minutes["value"]["number"] == 12
    assert list(inputs) == ["stage"]
    [add] = listing["controls"]
    assert [field["name"] for field in add["fields"]] == ["company"]


async def test_the_metrics_of_a_row_are_first_and_details_does_not_repeat_the_number(
    manifests, declared_services, druks_db
):
    """The metrics also show the stage. A person can edit it, so its input stays in Details."""
    app_file = COUNTED_LEADS.replace("name: stage,", "name: stage, label: Progress,")
    records = await load_records(manifests, druks_db, "lead_metrics", app_file)
    lead = await add_row(druks_db, records.Lead, {"company": "One", "stage": "new"})
    await add_row(druks_db, records.Contact, {"_lead_id": lead, "code": "a", "minutes": 12})
    path = f"/api/apps/lead_metrics/pages/lead/{lead}"
    async with asgi_client(mount_app_files()) as client:
        plain = (await client.get(path)).json()
        plain_list = (await client.get("/api/apps/lead_metrics/pages/lead")).json()

    app_file = app_file.replace(
        "  - name: Lead",
        """  - name: Lead
    metrics:
      - stage
      - {field: minutes, label: Call time, description: "For {{ record.company }}"}""",
    )
    await load_records(manifests, druks_db, "lead_metrics", app_file)
    async with asgi_client(mount_app_files()) as client:
        page = (await client.get(path)).json()
        listing = (await client.get("/api/apps/lead_metrics/pages/lead")).json()

    [minutes] = next(blocks_of(page, "metrics"))["metrics"]
    assert (minutes["label"], minutes["value"]["number"], minutes["description"]) == (
        "Call time",
        12,
        "For One",
    )
    assert page["editAside"][0]["metrics"] == [minutes]
    assert not any(
        fact["label"] == "Minutes" for block in blocks_of(page, "facts") for fact in block["facts"]
    )
    assert read_row_form(page)[1] == read_row_form(plain)[1]
    assert listing["controls"] == plain_list["controls"]


async def test_the_row_description_reads_both_counts_of_each_product(
    manifests, declared_services, druks_db
):
    tracker = COUNTED_ITEMS.replace(
        "  - name: Product",
        """  - name: Product
    metrics:
      - field: open_items
        description: '{{ record.items - record.open_items }} closed by {{ record.team }}'""",
    )
    records = await load_records(manifests, druks_db, "product_lines", tracker)
    first = await add_row(druks_db, records.Product, {"name": "First", "team": "Support"})
    second = await add_row(druks_db, records.Product, {"name": "Second", "team": "Sales"})
    for code, state in [("a", "open"), ("b", "closed"), ("c", "closed")]:
        await add_row(druks_db, records.Item, {"_product_id": first, "code": code, "state": state})

    expected = [(first, 1, "2 closed by Support"), (second, 0, "0 closed by Sales")]
    async with asgi_client(mount_app_files()) as client:
        for product, count, line in expected:
            page = (await client.get(f"/api/apps/product_lines/pages/product/{product}")).json()
            [number] = next(blocks_of(page, "metrics"))["metrics"]
            assert (number["value"]["number"], number["description"]) == (count, line)


async def test_a_roadmap_metric_shows_the_list_size_and_reads_the_product_deadline(
    manifests, declared_services, druks_db
):
    tracker = COUNTED_ITEMS.replace(
        "    fields:",
        """    metrics:
      - field: roadmap
        description: >-
          {% if record.is_ready is false and record.due %}{{ record.points }} points due{% endif %}
    fields:
      - {name: is_ready, type: boolean}
      - {name: due, type: time}
      - {name: points, type: number}""",
        1,
    )
    records = await load_records(manifests, druks_db, "roadmap_metric", tracker)
    product = await add_row(
        druks_db,
        records.Product,
        {"name": "First", "is_ready": False, "due": datetime(2026, 12, 1, tzinfo=UTC), "points": 5},
    )
    await add_row(druks_db, records.Item, {"_product_id": product, "code": "a"})

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get(f"/api/apps/roadmap_metric/pages/product/{product}")).json()

    [roadmap] = next(blocks_of(page, "metrics"))["metrics"]
    assert (roadmap["value"]["number"], roadmap["description"]) == (1, "5 points due")
    facts = page["editAside"][0]["facts"]
    link = next(fact["value"] for fact in facts if fact["label"] == "Roadmap")
    assert link["description"] == "5 points due"
    assert link["link"]["page"] == "product.roadmap"


async def test_an_editable_metric_keeps_its_note_on_the_input(
    manifests, declared_services, druks_db
):
    tracker = COUNTED_ITEMS.replace(
        "    fields:",
        """    metrics:
      - {field: points, description: "For {{ record.team }}"}
    fields:
      - {name: points, type: number, editable: true, help: Enter an estimate.}""",
        1,
    )
    records = await load_records(manifests, druks_db, "edit_metric", tracker)
    row = await add_row(druks_db, records.Product, {"name": "First", "team": "Sales", "points": 0})
    async with asgi_client(mount_app_files()) as client:
        page = (await client.get(f"/api/apps/edit_metric/pages/product/{row}")).json()

    _, inputs = read_row_form(page)
    assert inputs["points"]["value"] == 0
    assert inputs["points"]["helpText"] == "Enter an estimate. For Sales"
    assert all(block["block"] != "metrics" for block in page["editAside"])


async def test_only_the_record_that_days_reads_keeps_the_time_of_each_add(
    manifests, declared_services, druks_db
):
    app_file = COUNTED_LEADS.replace(
        "navigation: [Lead, Contact]",
        "  - name: Remark\n    fields:\n      - {name: text, type: text, key: true}",
    ).replace("key: true, editable: true", "key: true")
    await load_records(manifests, druks_db, "desk_times", app_file)
    connection = await druks_db.connection()

    assert "created_at" in await connection.run_sync(read_columns, "desk_times_contact")
    assert "created_at" not in await connection.run_sync(read_columns, "desk_times_remark")


async def test_the_table_and_the_list_action_leave_a_counted_field_out(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "desk_storage", COUNTED_LEADS)
    await add_row(druks_db, records.Lead, {"company": "One"})
    connection = await druks_db.connection()
    columns = await connection.run_sync(read_columns, "desk_storage_lead")

    async with asgi_client(mount_app_files()) as client:
        response = await client.get("/api/apps/desk_storage/actions/records/lead")

    assert "minutes" not in columns
    [row] = response.json()["rows"]
    assert row["fields"] == {"company": "One", "city": None, "stage": None}


@pytest.mark.parametrize("has_page", [True, False])
async def test_the_app_and_row_metrics_count_only_the_callers_sign_ins(
    manifests, declared_services, druks_db, has_page
):
    tracker = (
        RECORDS.replace(
            "  - name: Peer\n    fields:",
            """  - name: Peer
    metrics: [inboxes]
    fields:
      - {name: inboxes, type: number, count: Inbox}""",
        )
        + """
fields:
  - {name: inboxes, type: number, count: Inbox}
metrics: [inboxes]
"""
    )
    name = "private_counts"
    if has_page:
        tracker = tracker.replace(
            "workflows:",
            'workflows:\n  - {name: sort, record: Inbox, steps: [{name: read, run: "true"}]}',
        )
        name = "private_page_counts"
    records = await load_records(manifests, druks_db, name, tracker)
    peer = await add_row(druks_db, records.Peer, {"repo": "team/desk"})
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    bo = await Account.get_or_create(druks_db, "bo@example.com")
    for account in (ana, bo):
        sign_in = await VaultSecret.connect(
            druks_db,
            Audience.service(records.Inbox.record.key_field.type),
            account_id=account.id,
            refresh_token="token",
            scopes=[],
            identity={"sub": account.id, "email": account.username},
        )
        await add_row(druks_db, records.Inbox, {"account": sign_in.id})

    async with call_as(ana) as client:
        page = (await client.get(f"/api/apps/{name}/pages/peer")).json()
        row = (await client.get(f"/api/apps/{name}/pages/peer/{peer}")).json()

    [number] = next(blocks_of(page, "metrics"))["metrics"]
    assert (number["label"], number["value"]["number"]) == ("Inboxes", 1)
    [inboxes] = row["blocks"][0]["metrics"]
    assert inboxes["value"]["number"] == 1


@pytest.mark.parametrize(
    ("options", "key", "reason"),
    [
        ({"editable": True}, "", "Remove 'editable'"),
        ({"key": True}, "", "Remove 'key'"),
        ({"title": True}, "", "Remove 'title'"),
        ({"many": True}, "", "Remove 'many'"),
        ({"choices": ["one"]}, "", "Remove 'choices'"),
        ({"minimum": 0}, "", "Remove 'minimum'"),
        ({"maximum": 9}, "", "Remove 'maximum'"),
        ({"default": 0}, ".default", "no key 'default'"),
        ({"type": "text"}, "", "type: number"),
        ({"count": "Lead"}, "", "one of"),
        ({"days": 0}, ".days", "The number 0 is below 1. Give 1 or more"),
        ({"sum": "unknown"}, ".sum", "Follow a 'many' field"),
        ({"sum": "calls.duration"}, ".sum", "duration"),
        ({"sum": "calls.code"}, ".sum", "End at a field of type 'number'"),
        ({"sum": "calls"}, ".sum", "End at a field of type 'number'"),
        ({"sum": "city.code"}, ".sum", "Follow a 'many' field"),
        ({"where": {"city": "Lima"}}, ".where.city", "Name a field of 'Contact'"),
        ({"where": {"code": "{{ record.who }}"}}, ".where.code", "is not one read of a field"),
        ({"where": {"code": "at {{ record.city }}"}}, ".where.code", "only one read"),
        ({"where": {"code": "{{ record.calls }}"}}, ".where.code", "do not compare"),
        ({"where": {"minutes": "{{ record.city }}"}}, ".where.minutes", "do not compare"),
        ({"where": {"minutes": "long"}}, ".where.minutes", "does not fit"),
        ({"sum": "Lead.minutes"}, ".sum", "count each other"),
        ({"where": {"minutes": "{{ record.minutes }}"}}, ".sum", "count each other"),
    ],
)
def test_the_check_refuses_an_invalid_counted_field(tmp_path, options, key, reason):
    app_file = yaml.safe_load(COUNTED_LEADS)
    app_file["records"][0]["fields"][4].update(options)
    path = tmp_path / "desk.yaml"
    path.write_text(
        yaml.safe_dump({"kind": "App", "apiVersion": "druks/v1", "name": "desk", **app_file})
    )

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    [line] = str(refused.value).splitlines()
    assert line.startswith(f"{path}: records.0.fields.4{key}:")
    assert reason in line


def test_a_filter_on_a_field_that_it_cannot_compare_takes_one_refusal(tmp_path):
    app_file = yaml.safe_load(COUNTED_LEADS)
    lead, contact = app_file["records"]
    contact["fields"].append({"name": "topics", "type": "text", "many": True})
    lead["fields"][4].update(where={"topics": 3})
    path = tmp_path / "desk.yaml"
    path.write_text(
        yaml.safe_dump({"kind": "App", "apiVersion": "druks/v1", "name": "desk", **app_file})
    )

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    assert str(refused.value) == (
        f"{path}: records.0.fields.4.where.topics: 'topics' names no value of 'Contact' that a "
        "filter compares. Name a field of 'Contact' that holds a text, a number, true or false, "
        "or a link to a row."
    )


@pytest.mark.parametrize("option", ["where: {state: open}", "days: 1"])
def test_a_filter_needs_a_count(tmp_path, option):
    path = tmp_path / "tracker.yaml"
    path.write_text(
        "apiVersion: druks/v1\nkind: App\nname: tracker\n"
        + COUNTED_ITEMS.replace("count: roadmap}", f"{option}}}")
    )

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    assert f"{path}: records.0.fields.3: Give a counted field" in str(refused.value)


def test_the_check_refuses_a_count_that_ends_at_a_field_with_many_values(tmp_path):
    app_file = yaml.safe_load(COUNTED_LEADS)
    lead, contact = app_file["records"]
    contact["fields"].append({"name": "topics", "type": "text", "many": True})
    lead["fields"][4] = {"name": "topics", "type": "number", "count": "calls.topics"}
    path = tmp_path / "desk.yaml"
    path.write_text(
        yaml.safe_dump({"kind": "App", "apiVersion": "druks/v1", "name": "desk", **app_file})
    )

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    assert str(refused.value) == (
        f"{path}: records.0.fields.4.count: 'calls.topics' gives no single value per row. "
        "End at a field that holds one value."
    )


def test_the_check_refuses_days_over_a_list_of_rows_without_a_key(tmp_path):
    """An answer replaces each row of such a list, so each row is new after it."""
    path = tmp_path / "tracker.yaml"
    path.write_text(
        "apiVersion: druks/v1\nkind: App\nname: tracker\n"
        + COUNTED_ITEMS.replace("count: roadmap}", "count: roadmap, days: 7}").replace(
            "{name: code, type: text, key: true}", "{name: code, type: text}"
        )
    )

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    assert (
        f"{path}: records.0.fields.3.days: The record 'Item' has no key, so an answer replaces "
        "all the rows of its list, and 'days' counts each row of 'Item' as new. Give 'Item' a "
        "field with 'key: true'."
    ) in str(refused.value)


def test_the_check_refuses_days_over_the_rows_of_a_list_of_rows_without_a_key(tmp_path):
    """The estimates have a key, and they go with the item that an answer replaces."""
    path = tmp_path / "tracker.yaml"
    path.write_text(
        "apiVersion: druks/v1\nkind: App\nname: tracker\n"
        + COUNTED_ITEMS.replace(
            "count: roadmap}", "sum: roadmap.estimates.points, days: 7}"
        ).replace("{name: code, type: text, key: true}", "{name: code, type: text}")
    )

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    assert (
        f"{path}: records.0.fields.3.days: The record 'Item' has no key, so an answer replaces "
        "all the rows of its list, and 'days' counts each row of 'Estimate' as new. Give 'Item' "
        "a field with 'key: true'."
    ) in str(refused.value)


@pytest.mark.parametrize(
    ("declaration", "key", "reason"),
    [
        ("{name: total, type: number}", "fields.0", "The app has no row"),
        ("{name: total, type: number, count: roadmap}", "fields.0.count", "Start with a record"),
        (
            '{name: total, type: number, count: Item, where: {state: "{{ record.team }}"}}',
            "fields.0.where.state",
            "The app has no row",
        ),
        (
            "{name: total, type: number, count: Item, hidden: true}",
            "fields.0.hidden",
            "Druks shows a field of the app only where the file names it. Remove 'hidden'.",
        ),
        (
            "{name: logo, type: file, image: true}",
            "fields.0.image",
            "An app has no picture field. Put 'image' on a file of a record.",
        ),
    ],
)
def test_the_app_counts_only_from_a_record(tmp_path, declaration, key, reason):
    path = tmp_path / "tracker.yaml"
    path.write_text(
        "apiVersion: druks/v1\nkind: App\nname: tracker\n"
        + COUNTED_ITEMS
        + f"fields: [{declaration}]\n"
    )

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    assert f"{path}: {key}:" in str(refused.value)
    assert reason in str(refused.value)


@pytest.mark.parametrize(
    ("entry", "key", "reason"),
    [
        ("unknown", "field", "Name a field of the app"),
        ("{field: total, value: 3}", "value", "no key 'value'"),
        ("{link: /all}", "link", "no key 'link'"),
        ('{field: total, description: "{{ app.unknown }}"}', "description", "no field 'unknown'"),
        ('{field: total, description: "{{ record.name }}"}', "description", "names nothing"),
    ],
)
def test_the_check_refuses_an_invalid_app_metric(tmp_path, entry, key, reason):
    path = tmp_path / "tracker.yaml"
    path.write_text(
        "apiVersion: druks/v1\nkind: App\nname: tracker\n"
        + COUNTED_ITEMS
        + "fields: [{name: total, type: number, count: Product}]\n"
        + f"metrics: [{entry}]\n"
    )

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    assert f"{path}: metrics.0.{key}:" in str(refused.value)
    assert reason in str(refused.value)


def test_the_check_refuses_a_number_twice_in_metrics(tmp_path):
    path = tmp_path / "tracker.yaml"
    path.write_text(
        "apiVersion: druks/v1\nkind: App\nname: tracker\n"
        + COUNTED_ITEMS
        + "fields: [{name: total, type: number, count: Product}]\n"
        + "metrics: [total, {field: total, label: Again}]\n"
    )

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    assert str(refused.value) == (
        f"{path}: metrics.1.field: 'total' occurs twice in metrics. Name it once."
    )


@pytest.mark.parametrize(
    ("entry", "key", "reason"),
    [
        ("unknown", "field", "Name a field of the record"),
        ("status", "field", "no field 'status'"),
        ("notes", "field", "Name a field that a list column can show"),
        ({"field": "items", "value": 3}, "value", "no key 'value'"),
        ({"link": "/all"}, "link", "no key 'link'"),
        (
            {"field": "items", "description": "{{ record.missing }}"},
            "description",
            "no field 'missing'",
        ),
        ({"field": "items", "description": "{{ record.roadmap }}"}, "description", "one text"),
        ({"field": "items", "description": "{{ record.first }}"}, "description", "one text"),
        ({"field": "items", "description": "{{ app.items }}"}, "description", "record.<name>"),
        ({"field": "items", "description": "{{ record }}"}, "description", "record.<name>"),
        ({"field": "items", "description": "{{ record[record.team] }}"}, "description", "by name"),
    ],
)
def test_the_check_refuses_an_invalid_row_metric(tmp_path, entry, key, reason):
    tracker = yaml.safe_load(COUNTED_ITEMS)
    product = tracker["records"][0]
    product["fields"].extend(
        [{"name": "first", "type": "Item"}, {"name": "notes", "type": "markdown"}]
    )
    product["metrics"] = [entry]
    path = tmp_path / "tracker.yaml"
    path.write_text(
        yaml.safe_dump({"kind": "App", "apiVersion": "druks/v1", "name": "tracker", **tracker})
    )

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    assert f"{path}: records.0.metrics.0.{key}:" in str(refused.value)
    assert reason in str(refused.value)


@pytest.mark.parametrize(
    ("change", "key"),
    [
        ({"needs": ["minutes"]}, "needs"),
        ({"runs": {"onRecordChange": ["Lead.minutes"]}}, "runs.onRecordChange"),
        ({"inputs": [{"name": "minutes"}]}, "inputs.0"),
        ({"outputs": [{"name": "minutes"}]}, "outputs.0"),
        ({"steps": [{"run": "true", "needs": ["minutes"]}]}, "steps.0.needs"),
        ({"steps": [{"run": "true", "when": "{{ record.minutes }}"}]}, "steps.0.when"),
        ({"steps": [{"ask": ["minutes"]}]}, "steps.0.ask"),
        (
            {"steps": [{"call": "desk.send", "with": {"text": "{{ record.minutes }}"}}]},
            "steps.0.with.text",
        ),
        ({"steps": [{"remove": "calls", "where": "{{ record.minutes }}"}]}, "steps.0.where"),
        ({"steps": [{"run": "true", "outputs": [{"name": "minutes"}]}]}, "steps.0"),
        (
            {
                "steps": [
                    {"outputs": [{"name": "note", "type": "text", "value": "{{ record.minutes }}"}]}
                ]
            },
            "steps.0.outputs.0.value",
        ),
    ],
)
def test_a_workflow_cannot_read_or_write_a_counted_field(tmp_path, change, key):
    app_file = yaml.safe_load(COUNTED_LEADS)
    workflow = app_file["workflows"][0]
    workflow.update(change)
    workflow["steps"][0]["name"] = "read"
    path = tmp_path / "desk.yaml"
    path.write_text(
        yaml.safe_dump({"kind": "App", "apiVersion": "druks/v1", "name": "desk", **app_file})
    )

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    assert f"{path}: workflows.0.{key}: Druks counts 'minutes' only on a page." in str(
        refused.value
    )


@pytest.mark.parametrize(
    ("step", "key", "name"),
    [
        ({"remove": "calls", "where": "{{ row.total }}"}, "where", "total"),
        (
            {"outputs": [{"name": "calls", "value": [{"total": 1}]}]},
            "outputs.0.value.0.total",
            "total",
        ),
    ],
)
def test_a_step_cannot_use_a_counted_field_of_a_listed_row(tmp_path, step, key, name):
    app_file = yaml.safe_load(COUNTED_LEADS)
    app_file["records"][1]["fields"].append({"name": "total", "type": "number", "count": "Lead"})
    app_file["workflows"][0]["steps"] = [{"name": "read", **step}]
    path = tmp_path / "desk.yaml"
    path.write_text(
        yaml.safe_dump({"kind": "App", "apiVersion": "druks/v1", "name": "desk", **app_file})
    )

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    assert f"{path}: workflows.0.steps.0.{key}: Druks counts '{name}' only on a page." in str(
        refused.value
    )
