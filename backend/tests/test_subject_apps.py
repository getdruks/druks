"""Two apps can each have a subject of one type and one id. The app that defines the
subject keeps them apart."""

import sys
from types import SimpleNamespace

import pytest
from druks.accounts.models import Account
from druks.api import subjects
from druks.contrib.software_factory.datastructures import PullRequest
from druks.contrib.software_factory.workflows import PullRequestReview
from druks.durable.exceptions import WorkflowError
from druks.durable.models import AgentCall, Run
from druks.durable.reads import get_statuses_for_subjects
from druks.inbox.routes import router as inbox_router
from druks.manifests.datastructures import WatchedCard
from druks.registry import get_workflow
from druks.services import Connection
from druks.services.github import Github
from druks.testing import asgi_client, seed_call, seed_run
from druks.workflows import Subject
from druks_field_notes.workflows import Summarize
from test_manifest_apps import (
    APP_FILE,
    POST_LISTS,
    add_row,
    call_as,
    load_records,
    mount_app_files,
    read_question_card,
    seed_question,
)


class Stray(Subject):
    """A subject that no app defines, because no app has the package of this module."""


async def add_posts(manifests, session, *names):
    """Load an App file with the record Post for each of ``names``, and give the first
    row of each record. The rows have one type and one id."""
    *others, last = names
    for name in others:
        (manifests / f"{name}.yaml").write_text(APP_FILE.replace("peer_tracker", name) + POST_LISTS)
    await load_records(manifests, session, last, POST_LISTS)
    posts = []
    for name in names:
        record = sys.modules[f"druks_manifest_{name}.manifest"].Post
        row_id = await add_row(session, record, {"code": "video", "name": f"Video of {name}"})
        posts.append(await session.get(record, row_id))
    return posts


def get_identity(row) -> tuple[str, str, str]:
    return (row.identity["app"], row.subject_type, str(row.id))


@pytest.mark.parametrize(
    ("subject", "identity"),
    [
        (
            Connection(Github, SimpleNamespace(id="sign-in-1")),
            {"app": "core", "type": "connection", "id": "sign-in-1"},
        ),
        (WatchedCard(id="mailgun"), {"app": "core", "type": "watched_card", "id": "mailgun"}),
    ],
    ids=["sign-in", "card of a service"],
)
def test_a_subject_of_druks_itself_names_the_app_core(subject, identity):
    assert subject.identity == identity


def test_a_subject_outside_every_app_package_has_no_identity():
    with pytest.raises(WorkflowError) as refused:
        get_identity(Stray(id="7"))

    assert str(refused.value) == (
        "test_subject_apps declares subject Stray outside every app package. Declare it in "
        "a module of the app's package, and import that module after the App class."
    )


async def test_two_app_files_with_one_record_name_have_a_table_and_an_identity_each(
    manifests, declared_services, druks_db
):
    desk, shop = await add_posts(manifests, druks_db, "desk_names", "shop_names")

    assert (type(desk).__tablename__, type(shop).__tablename__) == (
        "desk_names_post",
        "shop_names_post",
    )
    assert desk.identity == {"app": "desk_names", "type": "post", "id": 1}
    assert shop.identity == {"app": "shop_names", "type": "post", "id": 1}


async def test_each_app_reads_the_runs_and_the_calls_of_its_own_row(
    manifests, declared_services, druks_db
):
    desk, shop = await add_posts(manifests, druks_db, "desk_runs", "shop_runs")
    desk_run = await seed_run(druks_db, kind="desk_runs.publish", subject=desk, state="finished")
    shop_run = await seed_run(druks_db, kind="shop_runs.publish", subject=shop)
    desk_call = await seed_call(druks_db, desk_run, "write")
    shop_call = await seed_call(druks_db, shop_run, "write")

    for post, run, call in [(desk, desk_run, desk_call), (shop, shop_run, shop_call)]:
        identity = get_identity(post)
        assert [each.id for each in await Run.list_for_subject(druks_db, *identity)] == [run.id]
        assert (await Run.get_latest_for_subject(druks_db, *identity)).id == run.id
        calls = await AgentCall.list_for_subject(druks_db, *identity)
        assert [each.id for each in calls] == [call.id]


async def test_one_status_read_keeps_the_rows_of_two_apps_apart(
    manifests, declared_services, druks_db
):
    desk, shop = await add_posts(manifests, druks_db, "desk_status", "shop_status")
    failed = await seed_run(druks_db, kind="desk_status.publish", subject=desk, state="failed")
    await seed_run(druks_db, kind="shop_status.publish", subject=shop, state="finished")
    workflows = [get_workflow("desk_status.publish"), get_workflow("shop_status.publish")]

    statuses = await get_statuses_for_subjects(
        druks_db, [get_identity(desk), get_identity(shop)], workflows=workflows
    )

    assert statuses[get_identity(desk)].run == failed.id
    assert statuses[get_identity(shop)].state == "finished"
    assert [post.id for post in await type(desk).list_open()] == [desk.id]
    assert await type(shop).list_open() == []


async def test_open_subjects_groups_the_work_by_the_app_that_defines_the_subject(
    manifests, declared_services, druks_db
):
    desk, shop = await add_posts(manifests, druks_db, "desk_open", "shop_open")
    account = await Account.get_or_create(druks_db, "op@example.com")
    pull_request = PullRequest(id="acme/app#7")
    runs = {
        "desk": await seed_run(druks_db, kind="desk_open.publish", subject=desk),
        "shop": await seed_run(druks_db, kind="shop_open.publish", subject=shop),
        "review": await seed_run(druks_db, kind=PullRequestReview.kind, subject=pull_request),
        # Another app works on the pull request that Software Factory defines.
        "summary": await seed_run(druks_db, kind=Summarize.kind, subject=pull_request),
    }
    api = mount_app_files(account)
    api.include_router(subjects.router)

    async with asgi_client(api) as client:
        response = await client.get("/api/open-subjects")

    assert response.status_code == 200
    groups = {
        (subject["subjectApp"], subject["subjectType"], subject["subjectId"]): {
            (workflow["app"], workflow["run"]) for workflow in subject["workflows"]
        }
        for subject in response.json()["subjects"]
    }
    assert groups == {
        ("desk_open", "post", "1"): {("desk_open", runs["desk"].id)},
        ("shop_open", "post", "1"): {("shop_open", runs["shop"].id)},
        ("software_factory", "pull_request", "acme/app#7"): {
            ("software_factory", runs["review"].id),
            ("field_notes", runs["summary"].id),
        },
    }


async def test_inbox_names_the_row_of_the_app_of_each_question_and_each_failure(
    manifests, declared_services, druks_db
):
    desk, shop = await add_posts(manifests, druks_db, "desk_inbox", "shop_inbox")
    account = await Account.get_or_create(druks_db, "op@example.com")
    question = await seed_question(druks_db, "desk_inbox.publish", desk, account)
    failed = await seed_run(
        druks_db,
        kind="shop_inbox.publish",
        subject=shop,
        state="failed",
        account_id=account.id,
    )
    api = mount_app_files(account)
    api.include_router(inbox_router)

    async with asgi_client(api) as client:
        [asked] = (await client.get("/api/inbox/needs-you")).json()
        [update] = (await client.get("/api/inbox/updates")).json()
        counts = (await client.get("/api/inbox/waiting")).json()

    assert (asked["run"], asked["subjectApp"], asked["subjectId"], asked["title"]) == (
        question.id,
        "desk_inbox",
        "1",
        "Video of desk_inbox",
    )
    assert (update["run"], update["subjectApp"], update["subjectId"], update["title"]) == (
        failed.id,
        "shop_inbox",
        "1",
        "Video of shop_inbox",
    )
    assert counts == {
        "total": 1,
        "byApp": {"desk_inbox": 1},
        "byPage": {"/desk_inbox/post": 1},
    }


async def test_the_page_of_a_row_shows_the_work_of_its_own_app(
    manifests, declared_services, druks_db
):
    desk, shop = await add_posts(manifests, druks_db, "desk_pages", "shop_pages")
    account = await Account.get_or_create(druks_db, "op@example.com")
    question = await seed_question(druks_db, "desk_pages.publish", desk, account)
    failed = await seed_run(
        druks_db,
        kind="shop_pages.publish",
        subject=shop,
        state="failed",
        account_id=account.id,
    )

    async with call_as(account) as client:
        desk_page = (await client.get("/api/apps/desk_pages/pages/post/1")).json()
        shop_page = (await client.get("/api/apps/shop_pages/pages/post/1")).json()

    desk_gate, shop_gate = read_question_card(desk_page), read_question_card(shop_page)
    assert (desk_gate["subject"]["subjectApp"], desk_gate["status"]["run"]) == (
        "desk_pages",
        question.id,
    )
    assert (shop_gate["subject"]["subjectApp"], shop_gate["status"]["run"]) == (
        "shop_pages",
        failed.id,
    )
    assert desk_page["status"]["status"]["gate"] == "ask"
    assert shop_page["status"]["status"]["state"] == "failed"
