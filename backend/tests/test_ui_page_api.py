from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from druks.accounts.models import Account
from druks.api import runs
from druks.chat.models import Conversation
from druks.contrib.software_factory.workflows import PullRequestReview
from druks.durable.dbos_state import workflow_status
from druks.durable.models import Run
from druks.testing import seed_run
from druks_field_notes.models import Note
from druks_field_notes.workflows import Summarize
from sqlalchemy import update
from test_manifest_apps import (
    PAGE_RECORDS,
    add_mailbox,
    add_row,
    call_as,
    load_records,
    seed_question,
)


@pytest.fixture
async def note(druks_db) -> Note:
    return await Note.create(body="Fan noise on rack 3.")


async def test_the_roster_carries_the_page_table(druks_client: httpx.AsyncClient):
    roster = {entry["name"]: entry for entry in (await druks_client.get("/api/apps")).json()}

    pages = roster["field_notes"]["pages"]
    assert [page["name"] for page in pages] == [
        "notes",
        "new_note",
        "note",
        "note_history",
        "recent_notes",
    ]
    assert [page["path"] for page in pages] == [
        "/field_notes",
        "/field_notes/notes/new",
        "/field_notes/notes/{note_id}",
        "/field_notes/notes/{note_id}/history",
        "/field_notes/recent",
    ]
    by_name = {page["name"]: page for page in pages}
    assert by_name["note_history"]["parent"] == "note"
    assert by_name["note"]["parent"] == ""
    assert by_name["note"]["subjectType"] == "note"
    assert by_name["notes"]["subjectType"] == ""
    assert by_name["note_history"]["label"] == "note history"
    # Declaration order, so a tab strip reads the app's own order.
    assert by_name["recent_notes"]["order"] < by_name["new_note"]["order"]


async def test_the_landing_page_answers_at_the_bare_pages_path(druks_client: httpx.AsyncClient):
    response = await druks_client.get("/api/field_notes/pages")

    assert response.status_code == 200
    page = response.json()
    assert page["title"] == "Notes"
    # A header holds what a card holds: an action, a link, or both.
    action, link = page["controls"]
    (section,) = page["blocks"]
    assert (action["block"], link["block"]) == ("action", "link")
    assert action["fields"][0]["name"] == "body"
    (cards,) = section["blocks"]
    assert cards["cards"] == []
    [write] = cards["empty"]["controls"]
    assert (write["page"], write["tone"]) == ("new_note", "primary")


async def test_a_page_projects_the_app_data(druks_client: httpx.AsyncClient, note: Note):
    page = (await druks_client.get("/api/field_notes/pages")).json()

    (section,) = page["blocks"]
    assert section["block"] == "section"
    assert section["name"] == "recent"
    (cards,) = section["blocks"]
    (card,) = cards["cards"]
    assert card["title"] == f"Note {note.id}"
    assert card["blocks"][0]["text"] == "Fan noise on rack 3."
    assert card["controls"][0] == {
        "block": "link",
        "label": "Open",
        "page": "note",
        "arguments": {"note_id": str(note.id)},
        "url": "",
        "subject": None,
        "tone": "default",
    }


async def test_a_page_reads_its_route_parameter(druks_client: httpx.AsyncClient, note: Note):
    page = (await druks_client.get(f"/api/field_notes/pages/notes/{note.id}")).json()

    assert page["title"] == f"Note {note.id}"
    assert page["blocks"][0] == {"block": "markdown", "text": "Fan noise on rack 3."}


async def test_a_route_parameter_the_signature_rejects_answers_422(
    druks_client: httpx.AsyncClient,
):
    response = await druks_client.get("/api/field_notes/pages/notes/not-a-number")

    assert response.status_code == 422


async def test_a_literal_segment_answers_before_a_parameter(druks_client: httpx.AsyncClient):
    page = (await druks_client.get("/api/field_notes/pages/notes/new")).json()

    assert page["title"] == "Write a note"
    assert [block["block"] for block in page["blocks"]] == ["callout", "divider", "form"]


async def test_a_child_page_answers_under_its_parent(druks_client: httpx.AsyncClient, note: Note):
    response = await druks_client.get(f"/api/field_notes/pages/notes/{note.id}/history")

    assert response.status_code == 200
    assert response.json()["title"] == f"Note {note.id} history"


async def test_a_static_child_of_the_landing_page_answers(druks_client: httpx.AsyncClient):
    response = await druks_client.get("/api/field_notes/pages/recent")

    assert response.status_code == 200
    assert response.json()["title"] == "Recent notes"


async def test_the_new_note_menu_offers_an_action_and_a_link_to_the_inplace_form(
    druks_client: httpx.AsyncClient,
):
    page = (await druks_client.get("/api/field_notes/pages/recent")).json()

    [menu] = page["controls"]
    assert (menu["block"], menu["label"]) == ("menu", "New note")
    action, link = menu["controls"]
    assert action["operation"] == "write_note"
    assert link["page"] == "new_note"
    editor = await druks_client.get("/api/field_notes/pages/notes/new", params=link["arguments"])
    assert editor.json()["blocks"][-1]["layout"] == "inplace"


async def test_a_page_of_plain_values_serves_typed_values(
    druks_client: httpx.AsyncClient, note: Note
):
    response = await druks_client.get("/api/field_notes/pages/recent")

    assert response.status_code == 200
    metrics, columns, _, _ = response.json()["blocks"][0]["blocks"]
    assert metrics["metrics"] == [
        {
            "label": "Captured",
            "value": {"value": "number", "number": 1.0, "unit": "", "tone": "neutral"},
            "description": "",
        },
        {
            "label": "Summarized",
            "value": {"value": "number", "number": 0.0, "unit": "", "tone": "neutral"},
            "description": "Notes an agent has read.",
        },
    ]
    assert columns["blocks"][0]["facts"][0] == {
        "label": "Body",
        "value": {"value": "text", "text": note.body, "description": "", "link": None},
    }


async def test_an_undeclared_page_path_answers_404(druks_client: httpx.AsyncClient):
    response = await druks_client.get("/api/field_notes/pages/nowhere/at/all")

    assert response.status_code == 404


async def test_a_page_carries_the_region_that_follows_its_subject(
    druks_client: httpx.AsyncClient, note: Note
):
    page = (await druks_client.get(f"/api/field_notes/pages/notes/{note.id}")).json()

    region = page["blocks"][2]
    assert region["block"] == "section"
    assert region["name"] == "decision"
    assert region["follows"] == {"subjectType": "note", "subjectId": str(note.id)}
    [controls] = region["blocks"]
    assert controls["block"] == "gate_controls"
    assert not controls["status"]["gate"]


async def test_a_parked_run_puts_gate_controls_in_the_followed_region(
    druks_client: httpx.AsyncClient, druks_db, note: Note
):
    run = await seed_run(
        druks_db,
        kind=Summarize.kind,
        subject=note,
        state="parked",
        input_gate="review",
        input_request={"presentation": "in_app", "controls": ["approve"], "questions": []},
    )
    run.input_requested_at = datetime.now(UTC)
    await druks_db.flush()

    page = (await druks_client.get(f"/api/field_notes/pages/notes/{note.id}")).json()

    [controls] = page["blocks"][2]["blocks"]
    assert controls["status"]["run"] == run.id
    assert controls["status"]["gate"] == "review"


async def test_the_row_links_to_the_callers_questions_in_overview_order(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "peer_questions", PAGE_RECORDS)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    bo = await Account.get_or_create(druks_db, "bo@example.com")
    peer_id = await add_row(druks_db, records.Peer, {"repo": "acme/site"})
    other_id = await add_row(druks_db, records.Peer, {"repo": "acme/shop"})
    product_id = await add_row(druks_db, records.Product, {"name": "site"})
    peer = await druks_db.get(records.Peer, peer_id)
    other = await druks_db.get(records.Peer, other_id)
    product = await druks_db.get(records.Product, product_id)
    await seed_question(druks_db, "peer_questions.watch_peer", peer, ana)
    await seed_question(druks_db, "peer_questions.compare_peer", peer, ana)
    await seed_question(druks_db, "peer_questions.watch_peer", other, bo)
    first = await seed_question(druks_db, "peer_questions.watch_product", product, ana)
    first.input_requested_at = datetime(2026, 1, 1, tzinfo=UTC)
    await druks_db.flush()

    async with call_as(ana) as client:
        overview = (await client.get("/api/peer_questions/pages")).json()
        page = (await client.get(f"/api/peer_questions/pages/product/{product_id}")).json()

    [table] = overview["blocks"][0]["blocks"]
    assert page["questionRows"] == [row["cells"][-1]["link"] for row in table["rows"]]
    assert [link["subject"] for link in page["questionRows"]] == [
        {"subjectType": "product", "subjectId": str(product_id)},
        {"subjectType": "peer", "subjectId": str(peer_id)},
    ]


async def test_only_the_person_with_a_question_reads_the_other_rows(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "product_questions", PAGE_RECORDS)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    bo = await Account.get_or_create(druks_db, "bo@example.com")
    product_id = await add_row(druks_db, records.Product, {"name": "site"})
    product = await druks_db.get(records.Product, product_id)
    question = await seed_question(druks_db, "product_questions.watch_product", product, bo)
    path = f"/api/product_questions/pages/product/{product_id}"

    with patch.object(Run, "get_driving_runs", wraps=Run.get_driving_runs) as driving:
        async with call_as(ana) as client:
            ana_page = (await client.get(path)).json()
        ana_queries = [call.kwargs["identities"] for call in driving.call_args_list]

        driving.reset_mock()
        async with call_as(bo) as client:
            bo_page = (await client.get(path)).json()
        bo_queries = [call.kwargs["identities"] for call in driving.call_args_list]

    for identities in ana_queries:
        assert set(identities) == {("product", str(product_id))}
    assert ana_page["questionRows"] == []
    controls = ana_page["blocks"][0]["blocks"][0]
    assert controls["block"] == "gate_controls"
    assert controls["status"]["run"] == question.id
    assert controls["status"]["gate"] == "ask"

    assert bo_queries[0] == [("product", str(product_id))]
    assert bo_queries.count(None) == 1
    [link] = bo_page["questionRows"]
    assert link["subject"] == {"subjectType": "product", "subjectId": str(product_id)}


async def test_the_row_header_and_gate_show_the_failed_workflow(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "peer_failure", PAGE_RECORDS)
    peer_id = await add_row(druks_db, records.Peer, {"repo": "acme/site"})
    peer = await druks_db.get(records.Peer, peer_id)
    failed = await seed_run(
        druks_db,
        kind="peer_failure.compare_peer",
        subject=peer,
        state="failed",
        failure="The file is missing.",
    )
    finished_at = datetime(2099, 1, 2, tzinfo=UTC)
    await druks_db.execute(
        update(workflow_status)
        .where(workflow_status.c.workflow_uuid == failed.id)
        .values(updated_at=int(finished_at.timestamp() * 1000))
    )
    await druks_db.refresh(failed, ["updated_at"])

    ana = await Account.get_or_create(druks_db, "ana@example.com")
    async with call_as(ana) as client:
        page = (await client.get(f"/api/peer_failure/pages/peer/{peer_id}")).json()

    controls = page["blocks"][0]["blocks"][0]
    assert controls["block"] == "gate_controls"
    status = controls["status"]
    assert status["label"] == page["status"]["status"]["label"] == "Compare again"
    assert status["failure"] == "The file is missing."
    assert status["finishedAt"] == "2099-01-02T00:00:00Z"
    assert status["canRetry"] is True


async def test_the_row_owner_sees_the_failure_but_cannot_retry_another_accounts_run(
    manifests, declared_services, druks_db
):
    ana, bo, row = await add_mailbox(manifests, druks_db, "mail_failure")
    await seed_run(
        druks_db,
        kind="mail_failure.sort_mail",
        subject=row,
        account_id=bo.id,
        state="failed",
        failure="The folder is missing.",
    )

    async with call_as(ana) as client:
        page = (await client.get(f"/api/mail_failure/pages/mailbox/{row.id}")).json()

    status = page["blocks"][0]["blocks"][0]["status"]
    assert status["failure"] == "The folder is missing."
    assert status["canRetry"] is False


async def test_the_note_page_shows_when_work_was_cancelled_without_offering_a_retry(
    druks_client, druks_db, note
):
    await seed_run(
        druks_db, kind=Summarize.kind, subject=note, state="cancelled", failure="Wrong note."
    )

    page = (await druks_client.get(f"/api/field_notes/pages/notes/{note.id}")).json()

    [controls] = page["blocks"][2]["blocks"]
    status = controls["status"]
    assert status["failure"] == "Wrong note."
    assert status["finishedAt"]
    assert status["canRetry"] is False


async def test_a_deleted_conversation_prevents_a_retry_on_the_note_page(
    druks_client, druks_db, note
):
    failed = await seed_run(druks_db, kind=Summarize.kind, subject=note, state="failed")
    conversation = await Conversation.create(druks_db, account_id=failed.account_id)
    failed.conversation_id = conversation.id
    conversation.deleted_at = datetime.now(UTC)
    await druks_db.flush()

    page = (await druks_client.get(f"/api/field_notes/pages/notes/{note.id}")).json()

    [controls] = page["blocks"][2]["blocks"]
    assert controls["status"]["canRetry"] is False


async def test_the_retry_returns_the_new_id_and_names_only_the_workflow(
    manifests, declared_services, druks_db, monkeypatch
):
    records = await load_records(manifests, druks_db, "peer_retry", PAGE_RECORDS)
    peer_id = await add_row(druks_db, records.Peer, {"repo": "acme/site"})
    peer = await druks_db.get(records.Peer, peer_id)
    failed = await seed_run(druks_db, kind="peer_retry.compare_peer", subject=peer, state="failed")
    monkeypatch.setattr(Run, "retry", AsyncMock(return_value="next"))

    reply = await runs.retry_run(druks_db, failed.id)

    assert reply.run == "next"
    assert reply.message == "**Compare again** started again."


async def test_the_retry_names_only_the_workflow_when_it_has_no_row(
    druks_client, druks_db, monkeypatch
):
    failed = await seed_run(druks_db, kind=Summarize.kind, state="failed")
    monkeypatch.setattr(Run, "retry", AsyncMock(return_value="next"))

    reply = await druks_client.post(f"/api/runs/{failed.id}/retry")

    assert reply.json() == {"run": "next", "message": "**Summarize** started again."}


async def test_a_page_shows_where_the_work_on_each_subject_stands(
    druks_client: httpx.AsyncClient, druks_db, note: Note
):
    await seed_run(
        druks_db, kind=Summarize.kind, subject=note, state="failed", failure="The model timed out."
    )

    page = (await druks_client.get("/api/field_notes/pages/recent")).json()

    table = next(block for block in page["blocks"][0]["blocks"] if block["block"] == "table")
    status = table["rows"][0]["cells"][2]
    assert status["working"] == "summarizing"
    assert status["status"]["state"] == "failed"
    assert status["status"]["failure"] == "The model timed out."
    assert status["status"]["label"] == "Summarize"
    assert status["status"]["canRetry"] is True


async def test_a_page_shows_only_its_own_apps_runs_on_a_subject(
    druks_client: httpx.AsyncClient, druks_db, note: Note
):
    # Another app can run on the same subject; its newer run is not this app's work.
    own = await seed_run(druks_db, kind=Summarize.kind, subject=note, state="failed")
    await seed_run(druks_db, kind=PullRequestReview.kind, subject=note, state="running")

    page = (await druks_client.get("/api/field_notes/pages/recent")).json()

    table = next(block for block in page["blocks"][0]["blocks"] if block["block"] == "table")
    assert table["rows"][0]["cells"][2]["status"]["run"] == own.id


async def test_the_history_page_shows_the_domain_and_points_at_the_platform(
    druks_client: httpx.AsyncClient, note: Note
):
    page = (await druks_client.get(f"/api/field_notes/pages/notes/{note.id}/history")).json()

    timeline, progress, pointer = page["blocks"]
    # A domain event needs no status; the platform's own story is not here.
    assert timeline["items"][0]["title"] == "Captured"
    assert timeline["items"][0]["status"] is None
    # The note has no gist yet, and the page says so.
    assert progress["completed"] == 0.0
    assert pointer == {
        "block": "link",
        "label": "Everything druks did about this note",
        "page": "",
        "arguments": {},
        "url": "",
        "subject": {"subjectType": "note", "subjectId": str(note.id)},
        "tone": "default",
    }
