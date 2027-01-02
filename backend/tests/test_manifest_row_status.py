import pytest
import yaml
from conftest import hide_row, record_queries
from druks import models, ui
from druks.accounts.models import Account
from druks.catalog import Catalog
from druks.events.models import Event
from druks.manifests.check import check_manifests
from druks.manifests.exceptions import ManifestError
from druks.testing import asgi_client, seed_run
from test_manifest_apps import (
    APP_FILE,
    add_row,
    blocks_of,
    call_as,
    load_records,
    mount_app_files,
    read_cells,
    read_question_card,
    read_row_form,
    read_table,
    seed_question,
)

LEADS_AND_REPLIES = """
records:
  - name: Lead
    fields:
      - {name: company, type: text, key: true}
      - {name: stage, choices: [New, Won], status: true}
      - {name: replies, type: Reply, many: true}
  - name: Reply
    fields:
      - {name: code, type: slug, key: true}
      - {name: title, title: true}
      - {name: message, type: text}
      - {name: approval, type: approval, of: [message]}
      - {name: stage, type: text, status: true}
workflows:
  - name: follow_up
    record: Lead
    steps:
      - {name: read, run: "true"}
  - name: review_reply
    record: Reply
    label: Review reply
    steps:
      - {name: review, ask: [message], approves: approval}
"""

PRODUCTS_WITH_NO_WORKFLOW = """
records:
  - name: Product
    fields:
      - {name: name, type: text, key: true, editable: true}
      - {name: address, type: text}
"""


def get_app_file_with_bids(owner):
    app_file = yaml.safe_load(LEADS_AND_REPLIES)
    record = next(record for record in app_file["records"] if record["name"] == owner)
    record["fields"].append({"name": "bids", "type": "Bid", "many": True})
    app_file["records"].append(
        {"name": "Bid", "fields": [{"name": "item", "type": "text", "key": True}]}
    )
    app_file["workflows"].append(
        {"name": "price", "record": "Bid", "steps": [{"name": "read", "run": "true"}]}
    )
    return yaml.safe_dump(app_file)


async def add_lead(manifests, session, name, app_file=LEADS_AND_REPLIES):
    records = await load_records(manifests, session, name, app_file)
    lead_id = await add_row(session, records.Lead, {"company": "One", "stage": "Won"})
    return records, await session.get(records.Lead, lead_id)


async def add_reply(session, records, lead, title="Quote"):
    values = {"_lead_id": lead.id, "code": title.lower(), "title": title, "stage": "Draft"}
    reply_id = await add_row(session, records.Reply, values)
    return await session.get(records.Reply, reply_id)


def read_only_row(page):
    """The cells of the one row in the first table of ``page``."""
    table = next(blocks_of(page, "table"))
    [row] = table["rows"]
    return row["cells"]


def read_state(value):
    """The word that a person reads in the State column, or beside a title."""
    if value["value"] == "status":
        return value["label"]
    return ui.SubjectStatus.model_validate(value).to_markdown()


async def test_the_status_column_replaces_the_stage_column(manifests, declared_services, druks_db):
    await add_lead(manifests, druks_db, "lead_columns")
    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/lead_columns/pages/lead")).json()

    columns, _ = read_table(page, "lead")
    assert columns == ["Company", "Replies", "Stage"]
    assert read_only_row(page)[-1]["label"] == "Won"


async def test_the_header_shows_the_stage_in_place_of_details(
    manifests, declared_services, druks_db
):
    _, lead = await add_lead(manifests, druks_db, "lead_stage")
    async with asgi_client(mount_app_files()) as client:
        page = (await client.get(f"/api/apps/lead_stage/pages/lead/{lead.id}")).json()

    assert read_state(page["status"]) == "Won"
    assert not list(blocks_of(page, "facts"))
    assert page["blocks"][0]["count"] == 0


async def test_details_keeps_a_stage_that_a_person_can_edit(manifests, declared_services, druks_db):
    """Edit needs the place of the field for its input."""
    app_file = LEADS_AND_REPLIES.replace(
        "[New, Won], status: true", "[New, Won], status: true, editable: true"
    )
    _, lead = await add_lead(manifests, druks_db, "lead_edit", app_file)
    async with asgi_client(mount_app_files()) as client:
        page = (await client.get(f"/api/apps/lead_edit/pages/lead/{lead.id}")).json()

    _, inputs = read_row_form(page)
    assert read_state(page["status"]) == inputs["stage"]["value"] == "Won"


async def test_the_list_tab_uses_the_stage_of_the_reply(manifests, declared_services, druks_db):
    records, lead = await add_lead(manifests, druks_db, "reply_stage")
    await add_reply(druks_db, records, lead)
    async with asgi_client(mount_app_files()) as client:
        page = (await client.get(f"/api/apps/reply_stage/pages/lead/{lead.id}/replies")).json()

    assert read_only_row(page)[-1]["label"] == "Draft"


@pytest.mark.parametrize(
    ("state", "words"),
    [("parked", "Needs you"), ("running", "Working"), ("failed", "Failed"), ("finished", "Won")],
)
async def test_work_on_the_lead_comes_before_its_stage(
    manifests, declared_services, druks_db, state, words
):
    name = f"lead_{state}"
    _, lead = await add_lead(manifests, druks_db, name)
    caller = await Account.get_or_create(druks_db, "ana@example.com")

    if state == "parked":
        await seed_question(druks_db, f"{name}.follow_up", lead, caller)
    else:
        await seed_run(druks_db, kind=f"{name}.follow_up", subject=lead, state=state)
    async with call_as(caller) as client:
        page = (await client.get(f"/api/apps/{name}/pages/lead/{lead.id}")).json()

    assert page["status"]["default"] == "Won"
    assert read_state(page["status"]) == words


async def test_the_line_under_the_title_names_the_reply_that_waits(
    manifests, declared_services, druks_db
):
    """The list and the header keep the word of the lead, and the line opens the reply."""
    records, lead = await add_lead(manifests, druks_db, "lead_wait")
    reply = await add_reply(druks_db, records, lead)
    caller = await Account.get_or_create(druks_db, "ana@example.com")
    await seed_question(druks_db, "lead_wait.review_reply", reply, caller)
    async with call_as(caller) as client:
        listing = (await client.get("/api/apps/lead_wait/pages/lead")).json()
        page = (await client.get(f"/api/apps/lead_wait/pages/lead/{lead.id}")).json()

    title, *_, state = read_only_row(listing)
    [line] = title["related"]
    assert line["label"] == "“Quote” needs you"
    [item] = next(blocks_of(page, "list"))["items"]
    assert (
        line["link"]["subject"]
        == item["link"]["subject"]
        == {"subjectApp": "lead_wait", "subjectType": "reply", "subjectId": str(reply.id)}
    )
    assert read_state(state) == read_state(page["status"]) == "Won"


async def test_only_the_page_of_the_reply_has_the_card_of_its_question(
    manifests, declared_services, druks_db
):
    records, lead = await add_lead(manifests, druks_db, "reply_card")
    reply = await add_reply(druks_db, records, lead)
    caller = await Account.get_or_create(druks_db, "ana@example.com")
    question = await seed_question(druks_db, "reply_card.review_reply", reply, caller)
    async with call_as(caller) as client:
        lead_page = (await client.get(f"/api/apps/reply_card/pages/lead/{lead.id}")).json()
        tab = (await client.get(f"/api/apps/reply_card/pages/lead/{lead.id}/replies")).json()
        page = (await client.get(f"/api/apps/reply_card/pages/reply/{reply.id}")).json()

    # The shell shows no card for a row with no work of its own.
    assert not list(blocks_of(lead_page, "gate_controls"))
    assert not lead_page["questionLinks"]
    assert read_only_row(tab)[0]["work"]["gate"]
    assert next(blocks_of(tab, "list"))["items"][0]["state"]["label"] == "Needs you"
    assert read_question_card(page)["status"]["run"] == question.id


async def test_the_lead_names_the_failed_reply_that_shows_the_failure(
    manifests, declared_services, druks_db
):
    records, lead = await add_lead(manifests, druks_db, "reply_failure")
    active_reply = await add_reply(druks_db, records, lead, "Offer")
    failed_reply = await add_reply(druks_db, records, lead)
    await seed_run(druks_db, kind="reply_failure.review_reply", subject=active_reply)
    failure = await seed_run(
        druks_db, kind="reply_failure.review_reply", subject=failed_reply, state="failed"
    )
    async with asgi_client(mount_app_files()) as client:
        page = (await client.get(f"/api/apps/reply_failure/pages/lead/{lead.id}")).json()
        listing = (await client.get("/api/apps/reply_failure/pages/lead")).json()
        reply = (await client.get(f"/api/apps/reply_failure/pages/reply/{failed_reply.id}")).json()

    title, *_, state = read_only_row(listing)
    assert title["related"][0]["label"] == "“Quote” failed"
    assert next(blocks_of(page, "list"))["items"][0]["text"] == "Quote"
    assert read_state(state) == read_state(page["status"]) == "Won"
    assert read_question_card(reply)["status"]["run"] == failure.id


async def test_related_failures_precede_the_list_cut_and_open_their_section(
    manifests, declared_services, druks_db, monkeypatch
):
    records, lead = await add_lead(manifests, druks_db, "reply_cut")
    for title in ("Offer", "Quote", "Invoice", "Refund"):
        reply = await add_reply(druks_db, records, lead, title)
        await seed_run(druks_db, kind="reply_cut.review_reply", subject=reply, state="failed")
    await add_row(druks_db, records.Lead, {"company": "Newer"})
    monkeypatch.setattr(models, "BOARD_LIMIT", 1)
    async with asgi_client(mount_app_files()) as client:
        listing = (await client.get("/api/apps/reply_cut/pages/lead")).json()
        page = (await client.get(f"/api/apps/reply_cut/pages/lead/{lead.id}")).json()

    assert listing["listTotal"] == 2
    assert read_only_row(listing)[0]["text"] == "One"
    assert page["relatedMore"]["label"] == "1 more Reply"
    assert page["relatedMore"]["url"] == "#list_replies"
    assert next(blocks_of(page, "table"))["rows"][3]["cells"][0]["text"]


async def test_the_lead_says_nothing_about_a_reply_that_druks_works_on(
    manifests, declared_services, druks_db
):
    records, lead = await add_lead(manifests, druks_db, "reply_work")
    reply = await add_reply(druks_db, records, lead)
    await seed_run(druks_db, kind="reply_work.review_reply", subject=reply)
    async with asgi_client(mount_app_files()) as client:
        listing = (await client.get("/api/apps/reply_work/pages/lead")).json()
        page = (await client.get(f"/api/apps/reply_work/pages/lead/{lead.id}")).json()

    title, *_, state = read_only_row(listing)
    assert not title["description"]
    assert not page["description"]
    assert read_state(state) == read_state(page["status"]) == "Won"


async def test_the_first_question_for_the_caller_precedes_a_failure(
    manifests, declared_services, druks_db
):
    records, lead = await add_lead(manifests, druks_db, "reply_order")
    caller = await Account.get_or_create(druks_db, "ana@example.com")
    failed_reply = await add_reply(druks_db, records, lead, "Offer")
    first_reply = await add_reply(druks_db, records, lead, "Quote")
    second_reply = await add_reply(druks_db, records, lead, "Invoice")
    await seed_run(druks_db, kind="reply_order.review_reply", subject=failed_reply, state="failed")
    for reply in (second_reply, first_reply):
        await seed_question(druks_db, "reply_order.review_reply", reply, caller)
    async with call_as(caller) as client:
        page = (await client.get("/api/apps/reply_order/pages/lead")).json()

    assert [line["label"] for line in read_only_row(page)[0]["related"]] == [
        "2 Replys need you",
        "“Offer” failed",
    ]


async def test_a_lead_with_two_lists_names_a_row_in_the_order_of_the_tabs(
    manifests, declared_services, druks_db
):
    records, lead = await add_lead(manifests, druks_db, "lead_bids", get_app_file_with_bids("Lead"))
    bid_id = await add_row(druks_db, records.Bid, {"_lead_id": lead.id, "item": "Desk"})
    bid = await druks_db.get(records.Bid, bid_id)
    await seed_run(druks_db, kind="lead_bids.price", subject=bid, state="failed")
    await add_reply(druks_db, records, lead, "Offer")
    reply = await add_reply(druks_db, records, lead)
    await seed_run(druks_db, kind="lead_bids.review_reply", subject=reply, state="failed")

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get(f"/api/apps/lead_bids/pages/lead/{lead.id}")).json()

    assert {item["text"] for item in next(blocks_of(page, "list"))["items"]} == {"Quote", "Desk"}


async def test_the_lead_does_not_name_a_question_for_another_person(
    manifests, declared_services, druks_db
):
    records, lead = await add_lead(manifests, druks_db, "reply_caller")
    reply = await add_reply(druks_db, records, lead)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    bo = await Account.get_or_create(druks_db, "bo@example.com")
    await seed_question(druks_db, "reply_caller.review_reply", reply, bo)
    async with call_as(ana) as client:
        others = (await client.get("/api/apps/reply_caller/pages/lead")).json()
    async with call_as(bo) as client:
        own = (await client.get("/api/apps/reply_caller/pages/lead")).json()

    assert not read_only_row(others)[0].get("related")
    assert read_only_row(own)[0]["related"][0]["label"] == "“Quote” needs you"


async def test_the_lead_names_only_a_reply_that_the_caller_sees(
    manifests, declared_services, druks_db, monkeypatch
):
    records, lead = await add_lead(manifests, druks_db, "reply_visibility")
    private_reply = await add_reply(druks_db, records, lead, "Private")
    shared_reply = await add_reply(druks_db, records, lead, "Shared")
    for reply in (private_reply, shared_reply):
        await seed_run(
            druks_db, kind="reply_visibility.review_reply", subject=reply, state="failed"
        )
    hide_row(monkeypatch, records.Reply, private_reply.id)
    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/reply_visibility/pages/lead")).json()

    assert read_only_row(page)[0]["related"][0]["label"] == "“Shared” failed"


async def test_a_lead_at_work_still_names_the_reply_that_waits(
    manifests, declared_services, druks_db
):
    records, lead = await add_lead(manifests, druks_db, "own_work")
    reply = await add_reply(druks_db, records, lead)
    caller = await Account.get_or_create(druks_db, "ana@example.com")
    await seed_question(druks_db, "own_work.review_reply", reply, caller)
    await seed_run(druks_db, kind="own_work.follow_up", subject=lead)
    async with call_as(caller) as client:
        page = (await client.get("/api/apps/own_work/pages/lead")).json()

    title, *_, state = read_only_row(page)
    assert read_state(state) == "Won"
    assert title["work"]["state"] == "running"
    assert title["related"][0]["label"] == "“Quote” needs you"


async def test_the_reply_names_its_bid_and_the_lead_does_not(
    manifests, declared_services, druks_db
):
    records, lead = await add_lead(
        manifests, druks_db, "reply_bids", get_app_file_with_bids("Reply")
    )
    reply = await add_reply(druks_db, records, lead)
    bid_id = await add_row(druks_db, records.Bid, {"_reply_id": reply.id, "item": "Desk"})
    bid = await druks_db.get(records.Bid, bid_id)
    await seed_run(druks_db, kind="reply_bids.price", subject=bid, state="failed")

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get(f"/api/apps/reply_bids/pages/lead/{lead.id}/replies")).json()

    assert not page["description"]
    title, *_, state = read_only_row(page)
    assert next(blocks_of(page, "list"))["items"][0]["text"] == "Desk"
    assert "button" not in title
    assert read_state(state) == "Draft"


async def test_each_page_that_can_name_a_reply_of_a_lead_reads_again_with_the_dock(
    manifests, declared_services, druks_db
):
    records, lead = await add_lead(manifests, druks_db, "reply_changes")
    reply = await add_reply(druks_db, records, lead)
    async with asgi_client(mount_app_files()) as client:
        for path in ("lead", f"lead/{lead.id}", f"lead/{lead.id}/replies"):
            page = (await client.get(f"/api/apps/reply_changes/pages/{path}")).json()
            assert page["isRefreshedWithDock"]
        # A reply lists no row, so its page names none.
        page = (await client.get(f"/api/apps/reply_changes/pages/reply/{reply.id}")).json()

    assert "isRefreshedWithDock" not in page


async def test_a_tab_of_leads_reads_again_with_the_dock_under_a_row_without_a_workflow(
    manifests, declared_services, druks_db
):
    """No workflow works on an office. Each lead in its tab can name one of its replies."""
    app_file = yaml.safe_load(LEADS_AND_REPLIES)
    city = {"name": "city", "type": "text", "key": True, "editable": True}
    leads = {"name": "leads", "type": "Lead", "many": True}
    app_file["records"].append({"name": "Office", "fields": [city, leads]})
    records = await load_records(manifests, druks_db, "office_leads", yaml.safe_dump(app_file))
    office = await add_row(druks_db, records.Office, {"city": "Lima"})
    async with asgi_client(mount_app_files()) as client:
        page = (await client.get(f"/api/apps/office_leads/pages/office/{office}/leads")).json()

    assert page["isRefreshedWithDock"] is True


async def test_a_list_sends_the_same_number_of_queries_for_one_lead_and_many(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "lead_queries", LEADS_AND_REPLIES)
    counts = []
    # A transaction asks once which release is current.
    await Catalog.current(druks_db)
    async with asgi_client(mount_app_files()) as client:
        for companies in (["One"], ["Two", "Three", "Four", "Five"]):
            for company in companies:
                lead_id = await add_row(druks_db, records.Lead, {"company": company})
                lead = await druks_db.get(records.Lead, lead_id)
                reply = await add_reply(druks_db, records, lead, company)
                await seed_run(
                    druks_db, kind="lead_queries.review_reply", subject=reply, state="failed"
                )
            async with record_queries(druks_db) as queries:
                page = (await client.get("/api/apps/lead_queries/pages/lead")).json()
            counts.append(len(queries))

    titles = [row["cells"][0] for row in page["blocks"][0]["blocks"][0]["rows"]]
    assert len(titles) == 5
    for title in titles:
        assert title["related"][0]["label"] == f"“{title['text']}” failed"
    assert 0 < counts[0] == counts[1]


async def test_the_product_header_names_the_host_without_www(
    manifests, declared_services, druks_db
):
    tracker = PRODUCTS_WITH_NO_WORKFLOW.replace(
        "    fields:", '    url: "https://www.example.org/{{ record.name }}"\n    fields:'
    )
    records = await load_records(manifests, druks_db, "product_site", tracker)
    product = await add_row(druks_db, records.Product, {"name": "desk"})
    async with asgi_client(mount_app_files()) as client:
        page = (await client.get(f"/api/apps/product_site/pages/product/{product}")).json()

    link = page["external"]
    assert (link["label"], link["url"]) == ("Open on example.org", "https://www.example.org/desk")


async def test_the_link_of_the_header_can_read_a_count(manifests, declared_services, druks_db):
    app_file = yaml.safe_load(LEADS_AND_REPLIES)
    record = app_file["records"][0]
    record["url"] = "https://desk.example/{{ record.company }}/{{ record.total }}"
    record["fields"].append({"name": "total", "type": "number", "count": "replies"})
    records, lead = await add_lead(manifests, druks_db, "lead_site", yaml.safe_dump(app_file))
    await add_reply(druks_db, records, lead)
    async with asgi_client(mount_app_files()) as client:
        page = (await client.get(f"/api/apps/lead_site/pages/lead/{lead.id}")).json()
        tab = (await client.get(f"/api/apps/lead_site/pages/lead/{lead.id}/replies")).json()

    link = page["external"]
    assert (link["label"], link["url"]) == ("Open on desk.example", "https://desk.example/One/1")
    assert tab["external"] == link


@pytest.mark.parametrize(
    "address", [None, "ftp://example.org", "http://[", "https://a.org and https://b.org"]
)
async def test_the_header_omits_a_link_without_one_web_address(
    manifests, declared_services, druks_db, address
):
    tracker = PRODUCTS_WITH_NO_WORKFLOW.replace(
        "    fields:", '    url: "{{ record.address }}"\n    fields:'
    )
    records = await load_records(manifests, druks_db, "product_address", tracker)
    product = await add_row(druks_db, records.Product, {"name": "desk", "address": address})
    async with asgi_client(mount_app_files()) as client:
        page = (await client.get(f"/api/apps/product_address/pages/product/{product}")).json()

    assert "external" not in page


async def test_a_plain_address_links_from_details_and_the_list_without_a_url_key(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "plain_address", PRODUCTS_WITH_NO_WORKFLOW)
    address = "http://example.org/desk"
    product = await add_row(druks_db, records.Product, {"name": "desk", "address": address})
    async with asgi_client(mount_app_files()) as client:
        listing = (await client.get("/api/apps/plain_address/pages/product")).json()
        page = (await client.get(f"/api/apps/plain_address/pages/product/{product}")).json()

    [table] = listing["blocks"][0]["blocks"]
    assert read_cells(table)[0][1] == (address, address)
    [address_fact] = page["editAside"][0]["facts"]
    value = address_fact["value"]
    assert (value["text"], value["link"]["url"]) == (address, address)


async def test_an_address_that_names_a_row_without_a_page_opens_the_site(
    manifests, declared_services, druks_db
):
    tracker = (
        PRODUCTS_WITH_NO_WORKFLOW
        + """
      - {name: sites, type: Site, many: true}
  - name: Site
    fields:
      - {name: address, type: text, key: true}
"""
    )
    records = await load_records(manifests, druks_db, "product_sites", tracker)
    product = await add_row(druks_db, records.Product, {"name": "desk"})
    address = "https://example.org/desk"
    await add_row(druks_db, records.Site, {"_product_id": product, "address": address})
    async with asgi_client(mount_app_files()) as client:
        page = (await client.get(f"/api/apps/product_sites/pages/product/{product}/sites")).json()

    [table] = page["blocks"][0]["blocks"]
    assert read_cells(table) == [[(address, address)]]


@pytest.mark.parametrize(
    ("field", "reason"),
    [
        ({"type": "number"}, "Give the status field type 'text'"),
        ({"type": "text", "many": True}, "Remove 'many'"),
        ({"type": "text", "key": True}, "separate text field"),
        ({"title": True}, "separate text field"),
        ({"type": "number", "count": "replies"}, "counted field"),
    ],
)
def test_the_check_refuses_an_invalid_status_field(tmp_path, field, reason):
    app = yaml.safe_load(APP_FILE + LEADS_AND_REPLIES)
    fields = app["records"][0]["fields"]
    if field.get("key"):
        fields[0].pop("key")
    fields[1] = {"name": "stage", "status": True, **field}
    path = tmp_path / "desk.yaml"
    path.write_text(yaml.safe_dump(app))

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    assert "records.0.fields.1.status:" in str(refused.value)
    assert reason in str(refused.value)


def test_the_check_refuses_two_status_fields(tmp_path):
    app = yaml.safe_load(APP_FILE + LEADS_AND_REPLIES)
    app["records"][0]["fields"].append({"name": "progress", "type": "text", "status": True})
    path = tmp_path / "desk.yaml"
    path.write_text(yaml.safe_dump(app))

    with pytest.raises(ManifestError, match="Keep 'status' on one field"):
        check_manifests([path])


def test_the_check_refuses_a_status_without_a_workflow(tmp_path):
    path = tmp_path / "tracker.yaml"
    path.write_text(
        APP_FILE
        + PRODUCTS_WITH_NO_WORKFLOW.replace("name: address,", "name: address, status: true,")
    )

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    assert str(refused.value) == (
        f"{path}: records.0.fields.1.status: No workflow works on 'Product'. Remove 'status' or "
        "give the record a workflow."
    )


def test_the_check_refuses_a_status_on_the_app(tmp_path):
    app = yaml.safe_load(APP_FILE + PRODUCTS_WITH_NO_WORKFLOW)
    app["fields"] = [{"name": "total", "type": "number", "count": "Product", "status": True}]
    path = tmp_path / "tracker.yaml"
    path.write_text(yaml.safe_dump(app))

    with pytest.raises(ManifestError, match="The app has no row. Remove 'status'"):
        check_manifests([path])


@pytest.mark.parametrize(
    ("name", "reason"), [("missing", "no field 'missing'"), ("replies", "one text")]
)
def test_the_check_refuses_a_url_that_cannot_read_the_field(tmp_path, name, reason):
    app = yaml.safe_load(APP_FILE + LEADS_AND_REPLIES)
    app["records"][0]["url"] = "{{ record." + name + " }}"
    path = tmp_path / "desk.yaml"
    path.write_text(yaml.safe_dump(app))

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    assert "records.0.url:" in str(refused.value)
    assert reason in str(refused.value)


def test_the_check_refuses_a_url_that_starts_no_web_address(tmp_path):
    app = yaml.safe_load(APP_FILE + PRODUCTS_WITH_NO_WORKFLOW)
    app["records"][0]["url"] = "example.org/{{ record.name }}"
    path = tmp_path / "tracker.yaml"
    path.write_text(yaml.safe_dump(app))

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    assert str(refused.value) == (
        f"{path}: records.0.url: 'example.org/' starts no web address. Start 'url' with "
        "http:// or https://."
    )


@pytest.mark.parametrize(
    ("option", "value"), [("url", "{{ record.address }}"), ("metrics", ["address"])]
)
def test_the_check_refuses_what_only_a_row_page_shows_on_a_record_without_one(
    tmp_path, option, value
):
    app = yaml.safe_load(APP_FILE + PRODUCTS_WITH_NO_WORKFLOW.replace(", editable: true", ""))
    app["records"][0][option] = value
    path = tmp_path / "tracker.yaml"
    path.write_text(yaml.safe_dump(app))

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    assert str(refused.value) == (
        f"{path}: records.0.{option}: A row of 'Product' has no page, and only the page of "
        f"a row shows '{option}'. Remove '{option}', or give the record a workflow or an "
        "editable field."
    )


def test_the_check_refuses_views_on_a_record_that_no_page_lists(tmp_path):
    app = yaml.safe_load(APP_FILE + PRODUCTS_WITH_NO_WORKFLOW.replace(", editable: true", ""))
    app["records"][0]["views"] = [{"table": {}}]
    path = tmp_path / "tracker.yaml"
    path.write_text(yaml.safe_dump(app))

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    assert str(refused.value) == (
        f"{path}: records.0.views: No page reads the 'views' of 'Product'. Remove 'views', or "
        "give the record a workflow or an editable field."
    )


@pytest.mark.parametrize(("action", "word"), [("continue", "Approved"), ("stop", "Rejected")])
async def test_the_answer_to_an_approval_survives_the_end_of_work(
    manifests, declared_services, druks_db, action, word
):
    records, lead = await add_lead(manifests, druks_db, "reply_decision")
    reply = await add_reply(druks_db, records, lead)
    run = await seed_run(
        druks_db, kind="reply_decision.review_reply", subject=reply, state="finished"
    )
    run.answer_parked_at = run.created_at
    druks_db.add(
        Event(
            type="workflow.running",
            subject_app=reply.subject_app,
            subject_type=reply.subject_type,
            subject_id=str(reply.id),
            payload={
                "run": run.id,
                "approves": "approval",
                "result": {"action": action},
            },
        )
    )
    await druks_db.flush()
    async with asgi_client(mount_app_files()) as client:
        page = (await client.get(f"/api/apps/reply_decision/pages/reply/{reply.id}")).json()
    assert read_state(page["status"]) == word
    assert page["status"]["status"]["approved"] is (action == "continue")
