from datetime import UTC, datetime

import pytest
from druks.accounts.models import Account
from druks.manifests.check import check_manifests
from druks.manifests.exceptions import ManifestError
from druks.testing import asgi_client
from sqlalchemy.ext.hybrid import hybrid_method
from test_manifest_apps import APP_FILE, add_row, call_as, load_records, mount_app_files
from test_manifest_counts import TRACKER

DESK = """
navigation: [Lead, LeadNote]
records:
  - name: Lead
    fields:
      - {name: company, type: text, key: true, editable: true}
      - {name: notes, type: LeadNote, many: true}
  - name: LeadNote
    views:
      - timeline: {time: written_at}
    columns:
      - {field: text, description: "{{ record.author }}"}
    fields:
      - {name: code, type: text, key: true}
      - {name: text, title: true, editable: true}
      - {name: author, type: text}
      - {name: written_at, type: time}
"""

WRITTEN_AT = datetime(2026, 12, 4, 10, tzinfo=UTC)


async def test_the_timeline_shows_each_note_in_full_oldest_first(
    manifests, declared_services, druks_db
):
    """Each entry has the text, author, time and link of its note."""
    records = await load_records(manifests, druks_db, "note_timeline", DESK)
    text = "Send the list of parts and the price of each part. " * 10 + "Include delivery."
    reply_id = await add_row(
        druks_db,
        records.LeadNote,
        {"code": "B", "text": "Sent.", "author": "Bo", "written_at": WRITTEN_AT.replace(hour=11)},
    )
    request_id = await add_row(
        druks_db,
        records.LeadNote,
        {"code": "A", "text": text, "author": "Ana", "written_at": WRITTEN_AT},
    )

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/note_timeline/pages/lead_note")).json()

    [timeline] = page["blocks"][0]["blocks"]
    assert page["filters"] == []
    assert timeline["block"] == "timeline"
    assert [
        (item["title"], item["description"], item["when"], item["link"]["subject"])
        for item in timeline["items"]
    ] == [
        (
            text,
            "Ana",
            "2026-12-04T10:00:00Z",
            {"subjectType": "lead_note", "subjectId": str(request_id)},
        ),
        (
            "Sent.",
            "Bo",
            "2026-12-04T11:00:00Z",
            {"subjectType": "lead_note", "subjectId": str(reply_id)},
        ),
    ]


async def test_a_note_without_a_time_has_no_entry(manifests, declared_services, druks_db):
    """A note needs a value in ``written_at`` to appear on the timeline."""
    records = await load_records(manifests, druks_db, "note_times", DESK)
    await add_row(druks_db, records.LeadNote, {"code": "A", "text": "Call back."})

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/note_times/pages/lead_note")).json()

    [timeline] = page["blocks"][0]["blocks"]
    assert timeline["items"] == []


async def test_the_notes_tab_shows_only_the_notes_of_its_lead(
    manifests, declared_services, druks_db
):
    """The notes of another lead stay off the tab."""
    records = await load_records(manifests, druks_db, "lead_notes", DESK)
    lead = await add_row(druks_db, records.Lead, {"company": "Shop"})
    other_lead = await add_row(druks_db, records.Lead, {"company": "Mill"})

    for owner, text in [(lead, "Call back."), (other_lead, "Visit."), (lead, "Send prices.")]:
        values = {"_lead_id": owner, "code": text, "text": text, "written_at": WRITTEN_AT}
        await add_row(druks_db, records.LeadNote, values)

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get(f"/api/lead_notes/pages/lead/{lead}/notes")).json()

    [timeline] = page["blocks"][0]["blocks"]
    assert page["filters"] == []
    assert [item["title"] for item in timeline["items"]] == ["Call back.", "Send prices."]


async def test_a_hidden_note_has_no_entry(manifests, declared_services, druks_db, monkeypatch):
    """The timeline applies the access rule of the note for the caller."""
    records = await load_records(manifests, druks_db, "note_access", DESK)
    ana = await Account.get_or_create(druks_db, "ana@example.com")

    for text in ("Call back.", "Visit."):
        values = {"code": text, "text": text, "written_at": WRITTEN_AT}
        hidden = await add_row(druks_db, records.LeadNote, values)
    monkeypatch.setattr(
        records.LeadNote, "is_visible_to", hybrid_method(lambda row, account: row.id != hidden)
    )

    async with call_as(ana) as client:
        page = (await client.get("/api/note_access/pages/lead_note")).json()

    [timeline] = page["blocks"][0]["blocks"]
    assert [item["title"] for item in timeline["items"]] == ["Call back."]


async def test_the_switch_opens_the_timeline_by_address(manifests, declared_services, druks_db):
    """Timeline follows List when the table comes first in the file."""
    desk = DESK.replace("    views:", "    views:\n      - table: {}")
    await load_records(manifests, druks_db, "note_views", desk)

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/note_views/pages/lead_note?view=timeline")).json()

    [switch] = page["filters"]
    assert (switch["name"], switch["value"]) == ("view", "timeline")
    assert [(option["label"], option["value"]) for option in switch["options"]] == [
        ("List", ""),
        ("Timeline", "timeline"),
    ]
    assert page["blocks"][0]["blocks"][0]["block"] == "timeline"


@pytest.mark.parametrize(
    ("timeline", "reason"),
    [("{}", "Field required"), ("{time: name}", "'name' gives no single time")],
)
def test_the_check_refuses_an_invalid_timeline(tmp_path, timeline, reason):
    """The refusal identifies the missing or invalid time field on Product."""
    tracker = TRACKER.replace(
        "  - name: Product", f"  - name: Product\n    views:\n      - timeline: {timeline}"
    )
    path = tmp_path / "tracker.yaml"
    path.write_text(APP_FILE + tracker)

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    assert f"records.0.views.0.timeline.time: {reason}" in str(refused.value)
