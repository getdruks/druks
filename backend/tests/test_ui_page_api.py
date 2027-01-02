from datetime import UTC, datetime
from unittest.mock import AsyncMock

import httpx
import pytest
from druks import ui
from druks.chat.models import Conversation
from druks.contrib.software_factory.workflows import PullRequestReview
from druks.events.models import Event
from druks.testing import seed_run
from druks_field_notes.models import Note
from druks_field_notes.workflows import Summarize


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
    response = await druks_client.get("/api/apps/field_notes/pages")

    assert response.status_code == 200
    page = response.json()
    assert page["title"] == "Notes"
    # A header holds what a card holds: an action, a link, or both.
    action, link = page["controls"]
    (section,) = page["blocks"]
    assert (action["block"], link["block"]) == ("action", "link")
    assert action["fields"][0]["name"] == "body"
    (cards,) = section["blocks"]
    assert section["count"] == 0
    assert cards["cards"] == []
    [write] = cards["empty"]["controls"]
    assert action["icon"] == write["icon"] == "plus"
    assert "icon" not in link
    assert (write["page"], write["tone"]) == ("new_note", "primary")


async def test_a_page_projects_the_app_data(druks_client: httpx.AsyncClient, note: Note):
    page = (await druks_client.get("/api/apps/field_notes/pages")).json()

    (section,) = page["blocks"]
    assert section["block"] == "section"
    assert section["name"] == "recent"
    assert section["count"] == 1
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
    page = (await druks_client.get(f"/api/apps/field_notes/pages/notes/{note.id}")).json()

    assert page["title"] == f"Note {note.id}"
    assert page["blocks"][0]["action"]["arguments"] == {"note_id": note.id}


async def test_a_route_parameter_the_signature_rejects_answers_422(
    druks_client: httpx.AsyncClient,
):
    response = await druks_client.get("/api/apps/field_notes/pages/notes/not-a-number")

    assert response.status_code == 422


async def test_a_literal_segment_answers_before_a_parameter(druks_client: httpx.AsyncClient):
    page = (await druks_client.get("/api/apps/field_notes/pages/notes/new")).json()

    assert page["title"] == "Write a note"
    assert [block["block"] for block in page["blocks"]] == ["callout", "divider", "form"]


async def test_a_child_page_answers_under_its_parent(druks_client: httpx.AsyncClient, note: Note):
    response = await druks_client.get(f"/api/apps/field_notes/pages/notes/{note.id}/history")

    assert response.status_code == 200
    assert response.json()["title"] == f"Note {note.id} history"


async def test_a_static_child_of_the_landing_page_answers(druks_client: httpx.AsyncClient):
    response = await druks_client.get("/api/apps/field_notes/pages/recent")

    assert response.status_code == 200
    assert response.json()["title"] == "Recent notes"


async def test_the_new_note_menu_offers_an_action_and_a_link(druks_client: httpx.AsyncClient):
    page = (await druks_client.get("/api/apps/field_notes/pages/recent")).json()

    [menu] = page["controls"]
    assert (menu["block"], menu["label"]) == ("menu", "New note")
    action, link = menu["controls"]
    assert action["operation"] == "write_note"
    assert (link["page"], link["arguments"]) == ("new_note", {})


async def test_the_note_page_serves_one_form_with_and_without_edit(
    druks_client: httpx.AsyncClient, note: Note
):
    path = f"/api/apps/field_notes/pages/notes/{note.id}"
    page = (await druks_client.get(path)).json()
    editor = (await druks_client.get(path, params={"edit": 1})).json()

    assert editor == page
    assert not page["controls"]
    form = page["blocks"][0]
    assert (form["layout"], form["action"]["operation"]) == ("inplace", "edit_note")
    assert not form["action"]["link"]
    body, written_by = form["fields"]
    assert (body["name"], body["value"]) == ("body", note.body)
    # A fact of the form has a label and a value, and no name to send.
    assert written_by == {
        "label": "Written by",
        "value": {"value": "text", "text": "", "description": "", "link": None, "image": None},
    }


async def test_the_note_form_shows_the_saved_body(druks_client: httpx.AsyncClient, note: Note):
    response = await druks_client.post(
        f"/api/apps/field_notes/notes/{note.id}/body", json={"body": "Fan replaced."}
    )
    page = (await druks_client.get(f"/api/apps/field_notes/pages/notes/{note.id}")).json()

    assert response.json()["message"] == f"Note {note.id} saved."
    field, _ = page["blocks"][0]["fields"]
    assert field["value"] == "Fan replaced."


async def test_a_page_of_plain_values_serves_typed_values(
    druks_client: httpx.AsyncClient, note: Note
):
    response = await druks_client.get("/api/apps/field_notes/pages/recent")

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
        "value": {
            "value": "text",
            "text": note.body,
            "description": "",
            "link": None,
            "image": None,
        },
    }


async def test_an_undeclared_page_path_answers_404(druks_client: httpx.AsyncClient):
    response = await druks_client.get("/api/apps/field_notes/pages/nowhere/at/all")

    assert response.status_code == 404


async def test_a_page_carries_the_region_that_follows_its_subject(
    druks_client: httpx.AsyncClient, note: Note
):
    page = (await druks_client.get(f"/api/apps/field_notes/pages/notes/{note.id}")).json()

    region = page["blocks"][2]
    assert region["block"] == "section"
    assert region["name"] == "decision"
    assert region["follows"] == {
        "subjectApp": "field_notes",
        "subjectType": "note",
        "subjectId": str(note.id),
    }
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

    page = (await druks_client.get(f"/api/apps/field_notes/pages/notes/{note.id}")).json()

    [controls] = page["blocks"][2]["blocks"]
    assert controls["status"]["run"] == run.id
    assert controls["status"]["gate"] == "review"


async def test_the_note_page_shows_when_work_was_cancelled_without_offering_a_retry(
    druks_client, druks_db, note
):
    await seed_run(
        druks_db, kind=Summarize.kind, subject=note, state="cancelled", failure="Wrong note."
    )

    page = (await druks_client.get(f"/api/apps/field_notes/pages/notes/{note.id}")).json()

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
    await druks_db.flush()

    async def read_can_retry():
        page = (await druks_client.get(f"/api/apps/field_notes/pages/notes/{note.id}")).json()
        [controls] = page["blocks"][2]["blocks"]
        return controls["status"]["canRetry"]

    assert await read_can_retry() is True
    conversation.deleted_at = datetime.now(UTC)
    await druks_db.flush()
    assert await read_can_retry() is False


async def test_a_page_shows_where_the_work_on_each_subject_stands(
    druks_client: httpx.AsyncClient, druks_db, note: Note
):
    await seed_run(
        druks_db, kind=Summarize.kind, subject=note, state="failed", failure="The model timed out."
    )

    page = (await druks_client.get("/api/apps/field_notes/pages/recent")).json()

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

    page = (await druks_client.get("/api/apps/field_notes/pages/recent")).json()

    table = next(block for block in page["blocks"][0]["blocks"] if block["block"] == "table")
    assert table["rows"][0]["cells"][2]["status"]["run"] == own.id


async def test_the_history_page_shows_the_domain_and_points_at_the_platform(
    druks_client: httpx.AsyncClient, note: Note
):
    page = (await druks_client.get(f"/api/apps/field_notes/pages/notes/{note.id}/history")).json()

    activity, timeline, chart, progress, pointer = page["blocks"]
    assert activity["lines"] == []
    assert timeline["items"][0]["title"] == "Captured"
    assert chart["series"][0]["points"] == [len(note.body), None]
    assert timeline["items"][0]["status"] is None
    # The note has no gist yet, and the page says so.
    assert progress["completed"] == 0.0
    assert pointer == {
        "block": "link",
        "label": "Everything druks did about this note",
        "page": "",
        "arguments": {},
        "url": "",
        "subject": {
            "subjectApp": "field_notes",
            "subjectType": "note",
            "subjectId": str(note.id),
        },
        "tone": "default",
    }


async def test_note_activity_reads_the_review_and_the_workflows_summary(
    druks_client: httpx.AsyncClient, summarize, monkeypatch
):
    note = await summarize.subject
    reply = {"action": "approve", "answered_by": "sam@example.com", "note": "Ready."}
    monkeypatch.setattr("druks.durable.engine.recv", AsyncMock(return_value=reply))
    await summarize.review()
    await summarize.announce("note.gist_approved")
    await summarize.announce("note.printed", summary="Sent to the printer.")

    page = (await druks_client.get(f"/api/apps/field_notes/pages/notes/{note.id}/history")).json()
    activity = ui.SubjectActivity.model_validate(page["blocks"][0])
    assert [line["text"] for line in activity.lines] == [
        "Sent to the printer.",
        "sam@example.com approved the Note.",
        "Druks asked a question.",
    ]
    assert activity.lines[0]["workflow"] == "Summarize"
    assert "> Ready." in activity.to_markdown()
    assert "lines" not in activity.model_dump()


async def test_note_activity_leaves_out_a_note_of_another_app_with_the_same_id(
    druks_db, druks_client: httpx.AsyncClient, note: Note
):
    # A workflow of Field Notes can run on the note of another app.
    for subject_app, summary in [("field_notes", "Sent to the printer."), ("notebook", "Filed.")]:
        await Event.emit(
            druks_db,
            type="note.printed",
            app="field_notes",
            subject={**note.identity, "app": subject_app},
            kind=Summarize.kind,
            facts={"summary": summary},
        )

    page = (await druks_client.get(f"/api/apps/field_notes/pages/notes/{note.id}/history")).json()

    assert [line["text"] for line in page["blocks"][0]["lines"]] == ["Sent to the printer."]


async def test_note_activity_shows_the_200_newest_announcements_and_no_field_writes(
    druks_db, druks_client: httpx.AsyncClient, note: Note
):
    for number in range(201):
        druks_db.add(
            Event(
                type="note.printed",
                app="field_notes",
                subject_app="field_notes",
                subject_type=note.subject_type,
                subject_id=str(note.id),
                payload={"kind": Summarize.kind, "summary": f"Copy {number}."},
            )
        )
    await Event.emit(
        druks_db,
        type="fields.written",
        app="field_notes",
        subject=note.identity,
        kind=Summarize.kind,
        facts={"summary": "paper"},
        is_feed_only=True,
    )

    page = (await druks_client.get(f"/api/apps/field_notes/pages/notes/{note.id}/history")).json()

    assert [line["text"] for line in page["blocks"][0]["lines"]] == [
        f"Copy {number}." for number in range(200, 0, -1)
    ]


async def test_note_activity_names_the_workflow_of_a_failure_with_no_text(
    druks_db, druks_client: httpx.AsyncClient, note: Note
):
    await Event.emit(
        druks_db,
        type="workflow.failed",
        app="field_notes",
        subject=note.identity,
        kind=Summarize.kind,
    )

    page = (await druks_client.get(f"/api/apps/field_notes/pages/notes/{note.id}/history")).json()

    assert page["blocks"][0]["lines"][0]["text"] == "“Summarize” failed."


async def test_note_activity_says_that_a_person_started_a_workflow_again(
    druks_db, druks_client: httpx.AsyncClient, note: Note
):
    await Event.emit(
        druks_db,
        type="workflow.retried",
        app="field_notes",
        subject=note.identity,
        kind=Summarize.kind,
        facts={"person": "sam@example.com"},
    )

    page = (await druks_client.get(f"/api/apps/field_notes/pages/notes/{note.id}/history")).json()

    assert page["blocks"][0]["lines"][0]["text"] == "sam@example.com started “Summarize” again."
