from pathlib import Path

import pytest
from conftest import InTestModule, installation_key, record_queries
from druks.accounts.context import current_account_id
from druks.accounts.models import Account
from druks.apps.base import App
from druks.catalog import Catalog
from druks.contrib.software_factory.app import SoftwareFactory
from druks.contrib.software_factory.datastructures import PullRequest
from druks.contrib.software_factory.workflows import PullRequestReview
from druks.db import db_session
from druks.durable import AgentCall, Run
from druks.durable.datastructures import Subject
from druks.durable.reads import (
    get_statuses_for_subjects,
    get_subject_status,
    get_subject_statuses,
)
from druks.durable.schemas import SubjectSummary
from druks.models import StoredSubject
from druks.registry import iter_apps
from druks.testing import asgi_client, configure_app_for_test, make_settings, seed_dbos_status
from druks.workflows import Workflow
from druks_field_notes.workflows import Survey
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import event, select
from uuid_utils import uuid7


class _ThingSummary(SubjectSummary):
    title: str


TITLES = {1: "First", 2: "Second"}


class Thing(StoredSubject):
    __tablename__ = "faketest_things"

    def get_summary(self) -> _ThingSummary:
        return _ThingSummary(id=self.id, key=self.key, title=TITLES[self.id])

    @classmethod
    async def list_summaries(cls, account: Account | None) -> list[_ThingSummary]:
        return [thing.get_summary() for thing in await db_session().scalars(select(cls))]


class Ticket(Subject):
    """The other half of the contract: a subject with no row, whose id spans the
    separators a URL path is cut on."""

    @classmethod
    async def get_or_none(cls, id: str) -> "Ticket | None":
        if "#" in id:
            return cls(id=id)
        return

    def get_summary(self) -> _ThingSummary:
        return _ThingSummary(id=self.id, key=self.key, title=self.id.rpartition("#")[2])

    @classmethod
    async def list_summaries(cls, account: Account | None) -> list[_ThingSummary]:
        return [ticket.get_summary() for ticket in await cls.list_open()]


CALLERS: list[Account | None] = []


class Inbox(Subject):
    """A board scoped by who is asking."""

    @classmethod
    async def list_summaries(cls, account: Account | None) -> list[_ThingSummary]:
        CALLERS.append(account)
        return []


class _ThingApp(InTestModule, App):
    name = "faketest"
    # Its subjects are declared in this module, so the app owns them.
    package = __name__


class Flow(Workflow):
    async def run(self) -> None:
        pass


async def _seed_run(
    session,
    *,
    subject_id,
    subject_app="faketest",
    subject_type="thing",
    kind=Flow.kind,
    state="running",
    input_request=None,
    input_gate=None,
    failure=None,
):
    if state == "parked" and not input_gate:
        input_gate = "review"
    run = Run(
        account_id=(await Account.get_or_create(session, "op@example.com")).id,
        id=str(uuid7()),
        kind=kind,
        input_gate=input_gate,
        input_request=input_request,
        failure=failure,
    )
    session.add(run)
    await session.flush()
    await seed_dbos_status(
        session, run.id, state, subject={"app": subject_app, "type": subject_type, "id": subject_id}
    )
    return run


async def _seed_pull_request_run(session, **run):
    # Software Factory defines PullRequest, whichever app runs the workflow.
    return await _seed_run(
        session, subject_app="software_factory", subject_type="pull_request", **run
    )


async def _seed_call(session, run, *, agent, status="succeeded"):
    call = AgentCall(
        api_key_id=(await installation_key()).id,
        run_id=run.id,
        agent=agent,
        model="m",
        status=status,
        sandbox_host_id="h",
    )
    session.add(call)
    await session.flush()
    return call


@pytest.fixture
async def client(tmp_path: Path, druks_db, monkeypatch):
    # The real app mounts every app's routers before its catch-all 404, so the
    # fake app's router has to slot in there too — appending lands after the
    # catch-all and gets shadowed. Pulled back out on teardown; the app is a singleton.

    # A subject's timeline lists the runs of installed apps only.
    installed = iter_apps()
    monkeypatch.setattr("druks.registry.iter_apps", lambda: [*installed, _ThingApp])

    for subject_id in TITLES:
        await druks_db.merge(Thing(id=subject_id))
    await druks_db.flush()
    app = configure_app_for_test(settings=make_settings(tmp_path))

    catchall = next(
        i for i, r in enumerate(app.routes) if getattr(r, "path", "") == "/api/{path:path}"
    )
    mounted = len(app.router.routes)
    for subject_class in (Thing, Ticket):
        # Through the app, so the routes get its request dependencies like a
        # loaded app's do; then ahead of the catch-all, where the loader puts them.
        app.include_router(
            _ThingApp._get_subject_routes(subject_class), prefix="/api/apps/faketest"
        )
    added = app.router.routes[mounted:]
    del app.router.routes[mounted:]
    app.router.routes[catchall:catchall] = added
    try:
        async with asgi_client(app) as test_client:
            yield test_client
    finally:
        for route in added:
            app.router.routes.remove(route)


def test_a_subject_id_is_a_string_whatever_the_row_is_keyed_by(druks_db):
    # A row is keyed by an integer and every read of a subject id is a string — the
    # URL segment, the DBOS attribute, the dedup key. The header takes either and is
    # always the string, so no summary hand-stringifies a primary key.
    assert SubjectSummary.model_validate(Thing(id=7)).id == "7"
    assert SubjectSummary.model_validate(Ticket(id="owner/repo#7")).id == "owner/repo#7"

    # Only the id widens: a title that arrives as a number is still a mistake.
    with pytest.raises(ValidationError):
        _ThingSummary(id=7, key="7", title=7)


def test_a_summary_carries_the_subjects_own_key(druks_db):
    assert SubjectSummary.model_validate(Thing(id=7)).key == "thing 7"
    assert SubjectSummary.model_validate(Ticket(id="owner/repo#7")).key == "owner/repo#7"

    # A title nobody can read is what this field exists to prevent, so a missing
    # one and a blank one fail the same way.
    with pytest.raises(ValidationError):
        _ThingSummary(id=1, title="First")
    with pytest.raises(ValidationError):
        _ThingSummary(id=1, key="   ", title="First")


@pytest.mark.parametrize("username", ["ana@example.com", "bo@example.com"])
async def test_each_account_sees_a_shared_subject(druks_db, username):
    account = await Account.get_or_create(druks_db, username)

    assert Ticket(id="owner/repo#7").is_visible_to(account)


@pytest.mark.parametrize("username", ["ana@example.com", "bo@example.com", None])
async def test_a_shared_row_is_visible_with_or_without_an_account(druks_db, username):
    account = None
    if username:
        account = await Account.get_or_create(druks_db, username)
    row = await Thing.create()

    assert row.is_visible_to(account)
    visible_ids = await druks_db.scalars(select(Thing.id).where(Thing.is_visible_to(account)))
    assert row.id in set(visible_ids)


async def test_status_aggregates_across_runs_and_timeline_spans_them(client: TestClient, druks_db):
    # Subject "1" lived across two runs: an earlier finished one and a current
    # running one. Status is that of the running one, and the timeline is every run,
    # oldest first, each carrying its own agent calls.
    done = await _seed_run(druks_db, subject_id="1", kind=Survey.kind, state="finished")
    await _seed_call(druks_db, done, agent="prepare")
    live = await _seed_run(druks_db, subject_id="1", state="running")
    await _seed_call(druks_db, live, agent="implement", status="running")

    detail = (await client.get("/api/apps/faketest/thing/1")).json()
    assert detail["summary"] == {"id": "1", "key": "thing 1", "title": "First"}
    assert detail["status"]["state"] == "running"
    assert [entry["kind"] for entry in detail["timeline"]] == [Survey.kind, Flow.kind]
    # Calls group under their own run, not the subject at large.
    assert [c["agent"] for c in detail["timeline"][0]["agentCalls"]] == ["prepare"]
    assert [c["agent"] for c in detail["timeline"][1]["agentCalls"]] == ["implement"]


async def test_work_in_progress_takes_precedence_over_a_newer_failure(client, druks_db):
    active_run = await _seed_run(druks_db, subject_id="1", kind=Flow.kind, state="running")
    await _seed_run(druks_db, subject_id="1", kind=Survey.kind, state="failed")

    detail = (await client.get("/api/apps/faketest/thing/1")).json()

    assert detail["status"]["run"] == active_run.id


async def test_a_success_clears_only_its_own_workflows_failure(druks_db):
    failure = await _seed_run(druks_db, subject_id="1", kind=Survey.kind, state="failed")
    await _seed_run(druks_db, subject_id="1", kind=Flow.kind, state="cancelled")

    for subject_id in ("1", "2"):
        await _seed_run(
            druks_db, subject_id=subject_id, kind=PullRequestReview.kind, state="failed"
        )
        await _seed_run(
            druks_db, subject_id=subject_id, kind=PullRequestReview.kind, state="finished"
        )

    statuses = await get_subject_statuses(
        druks_db, "faketest", "thing", ["1", "2"], workflows=[Flow, Survey, PullRequestReview]
    )

    assert statuses["1"].run == failure.id
    assert statuses["2"].state == "finished"


async def test_parked_run_surfaces_needs_you(client: TestClient, druks_db):
    run = await _seed_run(
        druks_db,
        subject_id="1",
        state="parked",
        input_gate="approve_plan",
        input_request={"label": "Approve the plan"},
    )
    await _seed_call(druks_db, run, agent="generate_plan")

    detail = (await client.get("/api/apps/faketest/thing/1")).json()
    assert detail["status"]["state"] == "parked"
    assert detail["status"]["gate"] == "approve_plan"
    parked = detail["timeline"][-1]
    assert parked["inputRequest"] == {"label": "Approve the plan"}


async def test_status_carries_the_latest_run_failure(client: TestClient, druks_db):
    # A failed subject exposes its stop reason on the status, so a board can render
    # "why" without walking the timeline. An active or finished subject carries none.
    await _seed_run(druks_db, subject_id="1", state="failed", failure="profiler boom")

    status = (await client.get("/api/apps/faketest/thing/1")).json()["status"]
    assert status["state"] == "failed"
    assert status["failure"] == "profiler boom"

    await _seed_run(druks_db, subject_id="2", state="running")
    running = (await client.get("/api/apps/faketest/thing/2")).json()["status"]
    assert running["failure"] is None


async def test_a_board_reads_status_in_the_same_queries_however_many_rows(
    client: TestClient, druks_db
):
    # The board reads the whole page's status at once, and its /stream re-runs that
    # read every couple of seconds per viewer — so a second row costs no more
    # queries than the first. The ticket board lists one row per open run, so
    # seeding a run is what grows it.
    parked = await _seed_run(
        druks_db,
        subject_type="ticket",
        subject_id="owner/repo#1",
        state="parked",
        input_gate="approve_plan",
        input_request={"label": "Approve the plan"},
    )
    await _seed_call(druks_db, parked, agent="generate_plan")

    async def read_board() -> tuple[list[dict], int]:
        run_reads: list[str] = []

        def record(conn, cursor, statement, parameters, context, executemany):
            touches_runs = "durable_runs" in statement or "agent_calls" in statement
            if touches_runs and statement.lstrip().upper().startswith("SELECT"):
                run_reads.append(statement)

        engine = druks_db.bind.sync_connection
        event.listen(engine, "before_cursor_execute", record)
        try:
            body = (await client.get("/api/apps/faketest/ticket")).json()
        finally:
            event.remove(engine, "before_cursor_execute", record)
        return body["rows"], len(run_reads)

    one_row, reads_for_one = await read_board()

    running = await _seed_run(
        druks_db, subject_type="ticket", subject_id="owner/repo#2", state="running"
    )
    await _seed_call(druks_db, running, agent="implement", status="running")
    two_rows, reads_for_two = await read_board()

    assert [row["summary"]["id"] for row in one_row] == ["owner/repo#1"]
    rows = {row["summary"]["id"]: row for row in two_rows}
    # A parked row carries its gate ask and not its latest agent call; a running
    # row is the other way round.
    assert rows["owner/repo#1"]["status"]["gate"] == "approve_plan"
    assert rows["owner/repo#1"]["status"]["agent"] is None
    assert rows["owner/repo#2"]["status"]["agent"] == "implement"
    assert reads_for_two == reads_for_one


async def test_the_board_status_read_answers_for_every_id_it_is_given(druks_db):
    # One read covers the whole page, so every id it was asked about comes back —
    # a subject with no run at all included.
    live = await _seed_run(druks_db, subject_id="1", state="running")

    statuses = await get_subject_statuses(
        druks_db, "faketest", "thing", ["1", "2"], workflows=[Flow]
    )

    assert set(statuses) == {"1", "2"}
    assert statuses["1"].run == live.id
    assert statuses["2"].run is None


async def test_one_status_read_answers_for_subjects_of_every_type(druks_db):
    # A page can show two subject types, and one id under each names two subjects.
    thing = await _seed_run(druks_db, subject_id="1", state="running")
    ticket = await _seed_run(druks_db, subject_type="ticket", subject_id="1", state="parked")

    statuses = await get_statuses_for_subjects(
        druks_db,
        [("faketest", "ticket", "1"), ("faketest", "thing", "1"), ("faketest", "thing", "2")],
        workflows=[Flow],
    )

    assert statuses[("faketest", "ticket", "1")].run == ticket.id
    assert statuses[("faketest", "thing", "1")].run == thing.id
    assert statuses[("faketest", "thing", "2")].run is None


async def test_a_system_call_has_no_caller_even_with_a_default_account(druks_db):
    await Account.get_or_create(druks_db, "operator@example.com")
    token = current_account_id.set(None)
    try:
        assert not await Account.get_current(druks_db)
    finally:
        current_account_id.reset(token)


async def test_a_status_read_uses_the_given_account_without_loading_it_again(druks_db):
    account = await Account.get_or_create(druks_db, "reader@example.com")
    druks_db.expunge(account)
    # A transaction asks once which release is current.
    await Catalog.current(druks_db)

    async with record_queries(druks_db) as queries:
        await get_statuses_for_subjects(
            druks_db, [("faketest", "thing", "1")], workflows=[Flow], account=account
        )

    assert len([query for query in queries if query.startswith("SELECT")]) == 1


async def test_a_page_reads_a_whole_board_through_the_subject_class(druks_db):
    # What a declared page calls to fill a list of rows: the read the platform's
    # own board makes, reached without importing the durable read side.
    live = await _seed_run(druks_db, subject_id="1", state="running")
    parked = await _seed_run(
        druks_db, subject_type="ticket", subject_id="owner/repo#7", state="parked"
    )

    # A stored subject keys its rows by integer and answers by the id its summary
    # carries; an identity-only subject is asked with the id it already is.
    stored = await Thing.get_statuses([1, 2])
    tickets = await Ticket.get_statuses(["owner/repo#7", "owner/repo#9"])

    assert stored["1"].run == live.id
    assert stored["2"].run is None
    assert tickets["owner/repo#7"].run == parked.id
    assert tickets["owner/repo#9"].run is None


async def test_list_returns_every_subject_with_status(client: TestClient, druks_db):
    live = await _seed_run(druks_db, subject_id="1", state="running")
    await _seed_call(druks_db, live, agent="implement", status="running")

    body = (await client.get("/api/apps/faketest/thing")).json()
    rows = {row["summary"]["id"]: row for row in body["rows"]}
    assert rows["1"]["summary"]["title"] == "First"
    assert rows["1"]["status"]["state"] == "running"
    # "2" has no runs yet — it still lists, and carries no state.
    assert rows["2"]["status"]["state"] is None


async def _board_rows(app: type[App], session) -> list[tuple[str, str | None]]:
    endpoints = {
        route.path: route.endpoint for route in app._get_subject_routes(PullRequest).routes
    }
    board = await endpoints["/pull_request"](session, account=None)
    return [(row.summary.id, row.status.state) for row in board.rows]


async def test_a_board_on_a_shared_subject_type_shows_only_its_own_apps_runs(druks_db):
    # PullRequest belongs to software_factory. Its reviews keep "o/r#2" open and fail
    # on "o/r#1", where _ThingApp's own run is still running. Only _ThingApp works on
    # "o/r#3".
    await _seed_pull_request_run(druks_db, subject_id="o/r#1", state="running")
    await _seed_pull_request_run(druks_db, subject_id="o/r#3", state="running")
    await _seed_pull_request_run(
        druks_db, subject_id="o/r#1", kind=PullRequestReview.kind, state="failed"
    )
    await _seed_pull_request_run(
        druks_db, subject_id="o/r#2", kind=PullRequestReview.kind, state="failed"
    )

    assert sorted(await _board_rows(_ThingApp, druks_db)) == [
        ("o/r#1", "running"),
        ("o/r#3", "running"),
    ]
    assert sorted(await _board_rows(SoftwareFactory, druks_db)) == [
        ("o/r#1", "failed"),
        ("o/r#2", "failed"),
    ]


async def test_a_subject_class_reads_only_its_own_apps_runs(druks_db):
    # What an app's own page code reads. Software Factory's review failed on "o/r#1",
    # and another app's newer run works on it and on "o/r#3".
    review = await _seed_pull_request_run(
        druks_db, subject_id="o/r#1", kind=PullRequestReview.kind, state="failed"
    )
    await _seed_pull_request_run(druks_db, subject_id="o/r#1", state="running")
    await _seed_pull_request_run(druks_db, subject_id="o/r#3", state="running")

    statuses = await PullRequest.get_statuses(["o/r#1", "o/r#3"])

    assert (await PullRequest(id="o/r#1").get_status()).run == review.id
    assert (statuses["o/r#1"].run, statuses["o/r#3"].run) == (review.id, None)
    assert [pull_request.id for pull_request in await PullRequest.list_open()] == ["o/r#1"]


async def test_a_subject_class_reads_the_status_as_the_caller_sees_it(druks_db):
    # The person whose run failed can start it again, on a page and in each read.
    failed = await _seed_run(druks_db, subject_id="1", state="failed")
    thing = ("faketest", "thing", "1")

    account = await druks_db.get(Account, failed.account_id)
    token = current_account_id.set(account.id)
    try:
        statuses = [
            (await Thing.get_statuses([1]))["1"],
            await Thing(id=1).get_status(),
            (await _ThingApp.get_statuses_for_subjects(druks_db, [thing], account))[thing],
        ]
    finally:
        current_account_id.reset(token)
    statuses.append(await get_subject_status(druks_db, *thing, workflows=[Flow], account=account))

    assert [(status.run, status.can_retry) for status in statuses] == [(failed.id, True)] * 4


async def test_a_failure_gives_the_status_until_its_own_workflow_succeeds(druks_db):
    async def seed(number, *runs):
        return [
            await _seed_run(
                druks_db, subject_type="ticket", subject_id=f"o/r#{number}", kind=kind, state=state
            )
            for kind, state in runs
        ]

    # A newer success of another workflow leaves the failure as the status.
    [beside_a_success, _] = await seed(1, (Flow.kind, "failed"), (Survey.kind, "finished"))
    # A newer success of the same workflow replaces it.
    [_, succeeded] = await seed(2, (Flow.kind, "failed"), (Flow.kind, "finished"))
    # Someone cancelled other work after the failure.
    [before_a_cancellation, _] = await seed(3, (Survey.kind, "failed"), (Flow.kind, "cancelled"))
    # Of two failures, the newer start gives the status.
    [_, newer_failure] = await seed(4, (Survey.kind, "failed"), (Flow.kind, "failed"))
    # A cancelled run comes before a success, also a newer one.
    [cancelled, _] = await seed(5, (Flow.kind, "cancelled"), (Survey.kind, "finished"))

    tickets = [f"o/r#{number}" for number in range(1, 6)]
    statuses = await get_subject_statuses(
        druks_db, "faketest", "ticket", tickets, workflows=[Flow, Survey]
    )
    open_tickets = await Ticket.list_open(workflows=[Flow, Survey])

    assert [statuses[ticket].run for ticket in tickets] == [
        beside_a_success.id,
        succeeded.id,
        before_a_cancellation.id,
        newer_failure.id,
        cancelled.id,
    ]
    assert sorted(ticket.id for ticket in open_tickets) == ["o/r#1", "o/r#3", "o/r#4"]


async def test_the_board_and_its_stream_hand_the_caller_to_list_summaries(druks_db):
    # The stream keeps the caller after the request context ends.
    endpoints = {
        route.path: route.endpoint for route in _ThingApp._get_subject_routes(Inbox).routes
    }
    account = await Account.get_or_create(druks_db, "viewer@example.com")

    CALLERS.clear()
    await endpoints["/inbox"](druks_db, account=account)
    response = await endpoints["/inbox/stream"](engine=druks_db.bind, account=account)
    assert [caller.id for caller in CALLERS] == [account.id]

    await anext(response.body_iterator)
    await response.body_iterator.aclose()
    assert [caller.id for caller in CALLERS] == [account.id, account.id]


async def test_unknown_subject_is_404(client: TestClient, druks_db):
    assert (await client.get("/api/apps/faketest/thing/nope")).status_code == 404
    # An id the subject could never wear misses the same way, row or no row.
    assert (await client.get("/api/apps/faketest/ticket/nope")).status_code == 404


async def test_the_subject_route_returns_404_when_the_subject_refuses_access(client, monkeypatch):
    monkeypatch.setattr(Ticket, "is_visible_to", lambda self, account: False)

    response = await client.get("/api/apps/faketest/ticket/owner/repo%237")

    assert response.status_code == 404


async def test_an_id_spanning_separators_reaches_the_board_and_its_page(
    client: TestClient, druks_db
):
    # A row-less subject's id is free text — "owner/repo#7" carries the path
    # separator and the fragment marker, and both reads still key on the whole id.
    await _seed_run(druks_db, subject_type="ticket", subject_id="owner/repo#7", state="parked")

    board = (await client.get("/api/apps/faketest/ticket")).json()
    assert [row["summary"]["id"] for row in board["rows"]] == ["owner/repo#7"]

    detail = (await client.get("/api/apps/faketest/ticket/owner/repo%237")).json()
    assert detail["summary"] == {"id": "owner/repo#7", "key": "owner/repo#7", "title": "7"}
    assert detail["status"]["state"] == "parked"
    assert [entry["kind"] for entry in detail["timeline"]] == ["faketest.flow"]


@pytest.mark.parametrize("path", ["thing/nope", "ticket/owner/nope"])
async def test_a_subjects_stream_wins_over_the_greedy_id_matcher(
    client: TestClient, druks_db, path
):
    # The id matcher spans separators, so ``/stream`` has to stay a suffix and not
    # get swallowed into the id — whatever shape the id is. A stream for a subject
    # that names nothing says so and closes at once, which is what proves it got there.
    response = await client.get(f"/api/apps/faketest/{path}/stream")

    assert response.status_code == 200
    assert response.text == "event: gone\ndata: {}\n\n"


@pytest.mark.parametrize("subject_class", [Thing, Ticket])
def test_the_literal_routes_are_declared_ahead_of_the_id_matcher(subject_class):
    # FastAPI matches in declaration order; both boards would be unreachable if the
    # id matcher came first.
    router = _ThingApp._get_subject_routes(subject_class)
    prefix = f"/{subject_class.subject_type}"

    assert [route.path for route in router.routes] == [
        prefix,
        f"{prefix}/stream",
        f"{prefix}/{{subject_id:path}}/stream",
        f"{prefix}/{{subject_id:path}}",
    ]
