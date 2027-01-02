import httpx
import pytest
from druks.accounts.dependencies import current_account
from druks.api.server import _page_read_error_handler
from druks.apps.loader import load_app
from druks.registry import get_app_name
from druks.testing import asgi_client
from druks.ui import Action, Follows, Page
from druks.ui.exceptions import PageReadError
from druks_field_notes import pages
from druks_field_notes.models import Note
from fastapi import Depends, FastAPI


def failing_page(monkeypatch, project) -> FastAPI:
    """The test builds this FastAPI app with the page routes after ``project`` replaces a
    page. The shared server captured the real functions."""
    monkeypatch.setattr(pages.note, "function", project)
    app = load_app("field_notes")
    api = FastAPI()
    api.add_exception_handler(PageReadError, _page_read_error_handler)
    api.dependency_overrides[current_account] = lambda: None
    api.include_router(
        app._get_page_routes(),
        prefix="/api/apps/field_notes",
        dependencies=[Depends(current_account)],
    )
    return api


async def test_a_page_that_raises_says_which_page_and_nothing_more(monkeypatch):
    async def raising(note_id: int):
        raise RuntimeError("connection to postgres://secret@host failed")

    api = failing_page(monkeypatch, raising)
    async with asgi_client(api) as client:
        response = await client.get("/api/apps/field_notes/pages/notes/1")

    assert response.status_code == 500
    detail = response.json()["detail"]
    assert response.json()["error"] == "PAGE_FAILED"
    assert (
        detail == "Druks failed to read page 'note' of app 'field_notes': its own code raised "
        "RuntimeError. Fix the page in the app's code."
    )
    # Whatever the app's own code said stays in the log.
    assert "postgres" not in detail


async def test_a_page_that_answers_with_something_else_says_so(monkeypatch):
    async def not_a_page(note_id: int):
        return {"title": "Note"}

    api = failing_page(monkeypatch, not_a_page)
    async with asgi_client(api) as client:
        response = await client.get("/api/apps/field_notes/pages/notes/1")

    assert response.status_code == 500
    assert "not a Page" in response.json()["detail"]


async def test_a_page_naming_an_operation_the_app_lacks_says_which(monkeypatch):
    async def bad_action(note_id: int):
        return Page("Note", blocks=[Action(label="Go", operation="nowhere")])

    api = failing_page(monkeypatch, bad_action)
    async with asgi_client(api) as client:
        response = await client.get("/api/apps/field_notes/pages/notes/1")

    assert response.status_code == 500
    assert "nowhere" in response.json()["detail"]


@pytest.mark.parametrize(
    ("follows", "says"),
    [
        (
            Follows(subject_app="field_notes", subject_type="ticket", subject_id="7"),
            "serves no subject of that type",
        ),
        # Field Notes has a note of its own, so the routes of its notes are for that one.
        (
            Follows(subject_app="notebook", subject_type="note", subject_id="7"),
            "serves the note of app 'field_notes'",
        ),
    ],
    ids=["a type that the app does not serve", "the same type of another app"],
)
async def test_a_page_that_follows_a_subject_that_its_app_does_not_serve_says_so(
    monkeypatch, follows, says
):
    async def stray(note_id: int):
        return Page("Note", follows=follows)

    api = failing_page(monkeypatch, stray)
    async with asgi_client(api) as client:
        response = await client.get("/api/apps/field_notes/pages/notes/1")

    assert response.status_code == 500
    assert says in response.json()["detail"]


async def test_every_page_answers_for_the_proof_app(druks_client: httpx.AsyncClient, druks_db):
    note = await Note.create(body="Fan noise on rack 3.")

    for path in [
        "",
        "/recent",
        "/notes/new",
        f"/notes/{note.id}",
        f"/notes/{note.id}/history",
    ]:
        response = await druks_client.get(f"/api/apps/field_notes/pages{path}")
        assert response.status_code == 200, path
        assert response.json()["title"], path


@pytest.mark.parametrize(
    "path, says",
    [("/nowhere", 404), ("/notes/not-a-number", 422)],
)
async def test_a_page_read_that_cannot_resolve_says_which(
    druks_client: httpx.AsyncClient, path, says
):
    assert (await druks_client.get(f"/api/apps/field_notes/pages{path}")).status_code == says


def test_the_test_plugin_claims_every_installed_app():
    # An app's own suite imports its workflows module. A Workflow resolves its app at
    # definition. The loaded plugin makes that possible outside this repository.
    assert get_app_name("druks_field_notes") == "field_notes"
