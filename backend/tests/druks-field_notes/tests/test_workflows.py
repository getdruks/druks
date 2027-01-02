from types import SimpleNamespace
from unittest import mock

import pytest
from conftest import connect_service
from druks import ui
from druks.browser.enums import BrowserSessionStatus
from druks.notifications.models import Notification
from druks.notifications.services import get_rendered_ask
from druks.sandbox import SandboxSecret
from druks.sandbox.layout import get_repo_root
from druks.testing import run_workflow, seed_run
from druks.workflows import OperatorReply, current_workflow
from druks_field_notes.app import FieldNotes
from druks_field_notes.contracts import GistOutput
from druks_field_notes.models import Note, Repository
from druks_field_notes.workflows import Summarize, Survey


async def test_dispatch_starts_the_workflow_for_the_note(monkeypatch):
    note = Note(id=42)
    start = mock.AsyncMock(return_value="run-1")
    monkeypatch.setattr(Summarize, "start", staticmethod(start))

    run_id = await Summarize.dispatch(note=note)

    assert run_id == "run-1"
    start.assert_awaited_once_with(subject=note)


@pytest.mark.parametrize("heading", ["Review", "Does this note describe the fault?"])
async def test_a_review_shows_its_facts_and_table_on_the_dashboard_and_in_the_approval(
    druks_db, monkeypatch, heading
):
    note = await Note.create(body="Fan noise on rack 3.")
    run = await seed_run(druks_db, kind=Summarize.kind, subject=note)
    workflow = Summarize()
    workflow._workflow_id = run.id
    workflow._subject = note.identity
    shown = {}

    async def call_through(options, function, *args, **kwargs):
        return await function(*args, **kwargs)

    async def answer(*args, **kwargs):
        # What the dashboard and the approval read while the run waits.
        await druks_db.refresh(run)
        shown["ask"] = await run.get_ask()
        shown["approval"] = await get_rendered_ask(druks_db, run)
        return {"action": "approve"}

    monkeypatch.setattr("druks.durable.engine.run_step", call_through)
    # Druks sends the approval from a queue of its own.
    monkeypatch.setattr("druks.durable.engine.enqueue_workflow", mock.AsyncMock())
    monkeypatch.setattr("druks.durable.engine.recv", answer)

    context = [
        ui.Facts([ui.Fact("Body", note.body)]),
        ui.Table(columns=[ui.TableColumn("Rack")], rows=[ui.TableRow(["3"])]),
    ]
    token = current_workflow.set(workflow)
    try:
        if heading == "Review":
            reply = await workflow.review(context=context)
        else:
            reply = await OperatorReply.wait(
                input_request={"label": heading, "presentation": "in_app", "context": context}
            )
    finally:
        current_workflow.reset(token)

    assert reply.action == "approve"
    assert shown["ask"]["label"] == heading
    assert [block["block"] for block in shown["ask"]["context"]] == ["facts", "table"]
    assert shown["approval"]["body"] == (
        f"# {heading}\n\n- **Body**: Fan noise on rack 3.\n\n| Rack |\n| --- |\n| 3 |"
    )


async def test_a_review_offers_an_action_of_the_app_and_its_approval_keeps_it(
    druks_db, monkeypatch
):
    note = await Note.create(body="Fan noise on rack 3.")
    run = await seed_run(druks_db, kind=Summarize.kind, subject=note)
    workflow = Summarize()
    workflow._workflow_id = run.id
    workflow._subject = note.identity
    shown = {}

    async def call_through(options, function, *args, **kwargs):
        return await function(*args, **kwargs)

    async def answer(*args, **kwargs):
        await druks_db.refresh(run)
        shown["ask"] = await run.get_ask()
        shown["approval"] = await get_rendered_ask(druks_db, run)
        return {"action": "approve"}

    monkeypatch.setattr("druks.durable.engine.run_step", call_through)
    monkeypatch.setattr("druks.durable.engine.enqueue_workflow", mock.AsyncMock())
    monkeypatch.setattr("druks.durable.engine.recv", answer)
    archive = ui.Action(
        label="Archive",
        operation="archive_note",
        arguments={"note_id": note.id},
        confirm="Archive the note?",
    )

    reply = await workflow.review(context=[ui.Facts([ui.Fact("Body", note.body)]), archive])

    assert reply.action == "approve"
    stored = archive.model_dump(
        mode="json", by_alias=True, context={"action_url": f"/runs/{run.id}"}
    )
    assert shown["ask"]["context"][1] == stored
    assert shown["approval"]["blocks"][2] == stored
    assert shown["approval"]["body"] == "# Review\n\n- **Body**: Fan noise on rack 3.\n\nArchive"


async def test_a_review_offers_a_form_of_the_app_and_its_approval_keeps_it(druks_db, monkeypatch):
    note = await Note.create(body="Fan noise on rack 3.")
    run = await seed_run(druks_db, kind=Summarize.kind, subject=note)
    workflow = Summarize()
    workflow._workflow_id = run.id
    workflow._subject = note.identity
    shown = {}

    async def call_through(options, function, *args, **kwargs):
        return await function(*args, **kwargs)

    async def answer(*args, **kwargs):
        await druks_db.refresh(run)
        shown["ask"] = await run.get_ask()
        shown["approval"] = await get_rendered_ask(druks_db, run)
        return {"action": "approve"}

    monkeypatch.setattr("druks.durable.engine.run_step", call_through)
    monkeypatch.setattr("druks.durable.engine.enqueue_workflow", mock.AsyncMock())
    monkeypatch.setattr("druks.durable.engine.recv", answer)
    form = ui.Form(
        title="Rack 3",
        fields=[ui.TextAreaField(name="body", label="Note", is_required=True)],
        action=ui.Action(label="Write a note", operation="write_note"),
    )

    assert (await workflow.review(context=[form])).action == "approve"
    stored = form.model_dump(mode="json", by_alias=True, context={"action_url": f"/runs/{run.id}"})
    assert shown["ask"]["context"] == [stored]
    assert shown["approval"]["blocks"][1] == stored
    assert shown["approval"]["body"] == "# Review\n\n### Rack 3\n\nWrite a note"


async def test_summarize_keeps_one_status_that_each_report_replaces(druks_db, monkeypatch):
    note = await Note.create(body="Fan noise on rack 3.")
    run = await seed_run(druks_db, kind=Summarize.kind, subject=note)
    workflow = Summarize()
    workflow._workflow_id = run.id
    workflow._subject = note.identity
    workflow.subject = note
    summarize = mock.AsyncMock(return_value=GistOutput(gist="Fan 3 is loud."))

    async def call_through(options, function, *args, **kwargs):
        return await function(*args, **kwargs)

    monkeypatch.setattr("druks.durable.engine.run_step", call_through)
    # Druks sends the approval from a queue of its own.
    monkeypatch.setattr("druks.durable.engine.enqueue_workflow", mock.AsyncMock())
    monkeypatch.setattr(
        "druks.durable.engine.recv", mock.AsyncMock(return_value={"action": "approve"})
    )
    monkeypatch.setattr(FieldNotes, "summarize", staticmethod(summarize))
    token = current_workflow.set(workflow)
    try:
        await workflow.run_multistep()
    finally:
        current_workflow.reset(token)

    druks_db.expunge_all()
    status = await Notification.get_status(druks_db, run.id)
    # The gist took the place of the first report. The review's answer let the run continue.
    assert status.body == "- **Gist**: Fan 3 is loud."
    assert ui.Stack(status.blocks).blocks[0] == ui.Facts([ui.Fact("Gist", "Fan 3 is loud.")])


async def test_survey_writes_the_repository_gist(druks_db, monkeypatch):
    repository = await Repository.create(repo="acme/widgets")
    survey = mock.AsyncMock(return_value=GistOutput(gist="Widgets for every shelf."))
    monkeypatch.setattr(FieldNotes, "survey", staticmethod(survey))

    await run_workflow(Survey, subject=repository)

    survey.assert_awaited_once_with()
    assert (await Repository.get(id=repository.id)).gist == "Widgets for every shelf."


async def test_a_run_borrows_the_browser_of_its_account(druks_db, monkeypatch):
    """A workflow that run_workflow runs has an account, as a real run has. A
    browser session looks for that account's profile."""
    repository = await Repository.create(repo="acme/widgets")
    statuses = []

    async def survey():
        statuses.append(await FieldNotes.atlas.get_status())
        return GistOutput(gist="Widgets for every shelf.")

    monkeypatch.setattr(FieldNotes, "survey", staticmethod(survey))

    await run_workflow(Survey, subject=repository)

    assert statuses == [BrowserSessionStatus.NEEDS_LOGIN]


async def test_survey_workspace_clones_the_subject_repo(druks_db, monkeypatch):
    workflow = Survey()
    workflow.subject = await Repository.create(repo="acme/widgets")
    workflow.account_id = None
    host = SimpleNamespace(id="h1", ssh_username="exedev", agent_folder="")

    workspace = workflow.workspace_class(await workflow.subject)
    workspace.host = host

    assert (workspace.subject.repo, workspace.subject.ref) == ("acme/widgets", None)
    assert workspace.repo_path == get_repo_root("exedev")
    # The box's secret names the operator's vault row and the repo before the box exists.
    row = await connect_service(
        "github", identity={"app_id": "1", "slug": "druks-operator"}, secrets={"private_key": "pem"}
    )
    [secret] = await workflow.workspace_class.get_secrets(await workflow.subject)
    assert secret == SandboxSecret(
        name="github",
        secret_id=row.id,
        resources=("acme/widgets",),
        host="github.com",
        access="read",
    )
