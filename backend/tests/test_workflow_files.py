from contextlib import asynccontextmanager

from conftest import IDENTITY_HEADER, header_app
from druks.accounts.context import current_account_id
from druks.accounts.dependencies import current_account, current_session_account
from druks.accounts.models import Account
from druks.apps import loader
from druks.manifests.routes import router
from druks.testing import asgi_client
from fastapi import FastAPI

SCAN = """\
apiVersion: druks/v1
kind: Workflow
name: osv-scan-deps
description: Scans the dependencies of a repository.
runs:
  onDemand: true
steps:
  - {name: scan, run: "true"}
"""
SWEEP = """\
apiVersion: druks/v1
kind: Workflow
name: nightly-sweep-repos
runs:
  onSchedule: "0 3 * * *"
steps:
  - {name: hello, uses: say-hello-once}
"""
HELLO = """\
apiVersion: druks/v1
kind: Step
name: say-hello-once
run: echo hello
"""
ADMIN = {IDENTITY_HEADER: "admin@example.com"}


@asynccontextmanager
async def read_page_as(account):
    """A client of the Workflows page and of its writes, called by ``account``."""
    api = FastAPI()
    loader.load(api)
    api.include_router(router)
    api.dependency_overrides[current_account] = lambda: account
    api.dependency_overrides[current_session_account] = lambda: account
    token = current_account_id.set(account.id)
    try:
        async with asgi_client(api) as client:
            yield client
    finally:
        current_account_id.reset(token)


async def test_an_admin_sees_each_workflow_of_the_folder_with_its_note_and_its_controls(
    manifests, druks_db
):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    (manifests / "osv-scan-deps.yaml").write_text(SCAN)
    (manifests / "nightly-sweep-repos.yaml").write_text(SWEEP)
    (manifests / "say-hello-once.yaml").write_text(HELLO)
    (manifests / "weekly-count-repos.yaml").write_text(
        SCAN.replace("osv-scan-deps", "weekly-count-repos")
    )
    loader.load_installed_apps()
    (manifests / "osv-scan-deps.yaml").write_text(f"# A comment changes no run.\n{SCAN}")
    (manifests / "say-hello-once.yaml").write_text(HELLO.replace("echo hello", "echo bye"))
    (manifests / "weekly-count-repos.yaml").unlink()
    (manifests / "daily#read.yaml").write_text(SCAN.replace("osv-scan-deps", "daily-read-mail"))
    (manifests / "half-a-file.yaml").write_text("kind: Workflow\nname: half-a-file\n")
    (manifests / "no-yaml.yaml").write_text("kind: Workflow\nsteps: [\n")

    async with read_page_as(admin) as client:
        page = (await client.get("/api/workflows")).json()["page"]

    assert [control["label"] for control in page["controls"]] == ["New workflow"]
    assert [
        (
            card["title"],
            [block.get("title") or block["block"] for block in card["blocks"]],
            [control["label"] for control in card["controls"]],
        )
        for card in page["blocks"]
    ] == [
        ("Daily read mail", ["New"], ["Edit", "Remove"]),
        ("half-a-file.yaml", ["Not valid"], ["Edit", "Remove"]),
        ("Nightly sweep repos", ["Changed", "facts", "text"], ["Edit", "Remove"]),
        ("no-yaml.yaml", ["Not valid"], ["Edit", "Remove"]),
        ("Osv scan deps", ["facts", "form"], ["Edit", "Remove"]),
        ("Weekly count repos", ["Removed", "facts", "form"], []),
    ]
    # The name of a file that a person copied can hold a character that ends a path.
    edit = page["blocks"][0]["controls"][0]
    assert edit["url"] == "/workflows/edit?file=daily%23read.yaml"


async def test_an_invalid_file_keeps_the_card_of_the_workflow_that_druks_runs(manifests, druks_db):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    (manifests / "scan.yaml").write_text(SCAN)
    loader.load_installed_apps()
    (manifests / "scan.yaml").write_text(SCAN.replace("steps:", "stops:"))

    async with read_page_as(admin) as client:
        page = (await client.get("/api/workflows")).json()["page"]

    [card] = page["blocks"]
    assert card["title"] == "Osv scan deps"
    assert [block.get("title") or block["block"] for block in card["blocks"]] == [
        "Not valid",
        "facts",
        "form",
    ]


async def test_the_remove_of_a_card_removes_the_file_of_its_workflow(manifests, druks_db):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    (manifests / "scan.yaml").write_text(SCAN)
    loader.load_installed_apps()

    async with read_page_as(admin) as client:
        answer = (await client.get("/api/workflows")).json()
        [card] = answer["page"]["blocks"]
        _, remove = card["controls"]
        [operation] = [one for one in answer["operations"] if one["id"] == remove["operation"]]
        removed = await client.request(
            operation["method"], operation["path"].format(**remove["arguments"])
        )

    assert removed.status_code == 204
    assert list(manifests.iterdir()) == []


async def test_an_admin_reads_the_text_of_a_workflow_file_and_of_no_other_kind(
    manifests, druks_db, tmp_path
):
    await Account.get_or_create(druks_db, "admin@example.com")
    (manifests / "osv-scan-deps.yaml").write_text(SCAN)
    (manifests / "say-hello-once.yaml").write_text(HELLO)

    async with asgi_client(header_app(tmp_path)) as client:
        workflow = await client.get("/api/workflows/files/osv-scan-deps.yaml", headers=ADMIN)
        step = await client.get("/api/workflows/files/say-hello-once.yaml", headers=ADMIN)

    assert workflow.json() == {"text": SCAN}
    assert step.status_code == 404


async def test_a_save_of_a_new_workflow_makes_the_folder_and_the_file_of_its_name(
    manifests, druks_db, tmp_path
):
    await Account.get_or_create(druks_db, "admin@example.com")
    manifests.rmdir()

    async with asgi_client(header_app(tmp_path)) as client:
        created = await client.post("/api/workflows/files", json={"text": SCAN}, headers=ADMIN)

    assert (created.status_code, created.json()) == (201, {"file": "osv-scan-deps.yaml"})
    assert (manifests / "osv-scan-deps.yaml").read_text() == SCAN
    assert [path.name for path in tmp_path.iterdir()] == ["manifests"]


async def test_a_save_that_the_check_refuses_gives_each_refusal_and_leaves_the_folder(
    manifests, druks_db, tmp_path
):
    await Account.get_or_create(druks_db, "admin@example.com")
    (manifests / "scan.yaml").write_text(SCAN)

    async with asgi_client(header_app(tmp_path)) as client:
        refused = await client.post("/api/workflows/files", json={"text": SCAN}, headers=ADMIN)

    assert refused.status_code == 422
    assert refused.json()["detail"] == (
        "name: The name 'osv-scan-deps' is taken by scan.yaml. An installation has one part "
        "of each name. Give this one another name."
    )
    assert [path.name for path in manifests.iterdir()] == ["scan.yaml"]


async def test_a_save_refuses_a_file_of_another_kind(manifests, druks_db, tmp_path):
    await Account.get_or_create(druks_db, "admin@example.com")

    async with asgi_client(header_app(tmp_path)) as client:
        refused = await client.post("/api/workflows/files", json={"text": HELLO}, headers=ADMIN)

    assert refused.status_code == 422
    assert refused.json()["detail"].startswith(
        "kind: The Workflows page saves only a Workflow file, and this file has the kind 'Step'."
    )
    assert list(manifests.iterdir()) == []


async def test_a_save_of_a_new_workflow_replaces_no_file_of_the_folder(
    manifests, druks_db, tmp_path
):
    await Account.get_or_create(druks_db, "admin@example.com")
    copied = SCAN.replace("osv-scan-deps", "weekly-count-repos")
    (manifests / "osv-scan-deps.yaml").write_text(copied)

    async with asgi_client(header_app(tmp_path)) as client:
        refused = await client.post("/api/workflows/files", json={"text": SCAN}, headers=ADMIN)

    assert refused.status_code == 422
    assert refused.json()["detail"].startswith(
        "name: The folder has a file osv-scan-deps.yaml already"
    )
    assert (manifests / "osv-scan-deps.yaml").read_text() == copied


async def test_a_save_of_an_edit_replaces_the_file_and_keeps_its_name(
    manifests, druks_db, tmp_path
):
    await Account.get_or_create(druks_db, "admin@example.com")
    (manifests / "scan.yaml").write_text(SCAN)
    edited = SCAN.replace('run: "true"', 'run: "false"')
    renamed = SCAN.replace("osv-scan-deps", "osv-scan-repos")

    async with asgi_client(header_app(tmp_path)) as client:
        saved = await client.put(
            "/api/workflows/files/scan.yaml", json={"text": edited}, headers=ADMIN
        )
        refused = await client.put(
            "/api/workflows/files/scan.yaml", json={"text": renamed}, headers=ADMIN
        )
        missing = await client.put(
            "/api/workflows/files/other.yaml", json={"text": edited}, headers=ADMIN
        )

    assert (saved.status_code, saved.json()) == (200, {"file": "scan.yaml"})
    assert refused.status_code == 422
    assert refused.json()["detail"].startswith(
        "name: The file scan.yaml holds the workflow 'osv-scan-deps'"
    )
    assert missing.status_code == 404
    assert {path.name: path.read_text() for path in manifests.iterdir()} == {"scan.yaml": edited}


async def test_a_remove_takes_the_file_unless_another_file_names_it(manifests, druks_db, tmp_path):
    await Account.get_or_create(druks_db, "admin@example.com")
    (manifests / "say-hello-once.yaml").write_text(
        HELLO.replace("Step", "Workflow").replace(
            "run: echo hello", 'steps:\n  - {name: hello, run: "true"}'
        )
    )
    (manifests / "nightly-sweep-repos.yaml").write_text(SWEEP)

    async with asgi_client(header_app(tmp_path)) as client:
        refused = await client.delete("/api/workflows/files/say-hello-once.yaml", headers=ADMIN)
        removed = await client.delete(
            "/api/workflows/files/nightly-sweep-repos.yaml", headers=ADMIN
        )

    assert refused.status_code == 422
    assert refused.json()["detail"].startswith("nightly-sweep-repos.yaml: steps.0.uses: ")
    assert removed.status_code == 204
    assert [path.name for path in manifests.iterdir()] == ["say-hello-once.yaml"]


async def test_a_member_is_refused_on_each_route_of_the_workflow_files(
    manifests, druks_db, tmp_path
):
    await Account.get_or_create(druks_db, "admin@example.com")
    member = await Account.get_or_create(druks_db, "member@example.com")
    headers = {IDENTITY_HEADER: member.username}
    (manifests / "osv-scan-deps.yaml").write_text(SCAN)

    async with asgi_client(header_app(tmp_path)) as client:
        answers = [
            await client.get("/api/workflows/files/osv-scan-deps.yaml", headers=headers),
            await client.post("/api/workflows/files", json={"text": SWEEP}, headers=headers),
            await client.put(
                "/api/workflows/files/osv-scan-deps.yaml", json={"text": SCAN}, headers=headers
            ),
            await client.delete("/api/workflows/files/osv-scan-deps.yaml", headers=headers),
        ]

    assert [answer.status_code for answer in answers] == [403] * 4
    assert (manifests / "osv-scan-deps.yaml").read_text() == SCAN


async def test_an_edit_of_an_invalid_file_keeps_the_name_of_the_workflow_that_druks_runs(
    manifests, druks_db, tmp_path
):
    await Account.get_or_create(druks_db, "admin@example.com")
    api = header_app(tmp_path)
    (manifests / "scan.yaml").write_text(SCAN)
    loader.load_installed_apps()
    (manifests / "scan.yaml").write_text(SCAN.replace("steps:", "stops:"))
    renamed = SCAN.replace("osv-scan-deps", "osv-scan-repos")

    async with asgi_client(api) as client:
        address = "/api/workflows/files/scan.yaml"
        refused = await client.put(address, json={"text": renamed}, headers=ADMIN)
        saved = await client.put(address, json={"text": SCAN}, headers=ADMIN)

    assert refused.status_code == 422
    assert refused.json()["detail"].startswith(
        "name: The file scan.yaml holds the workflow 'osv-scan-deps'"
    )
    assert saved.status_code == 200
    assert (manifests / "scan.yaml").read_text() == SCAN


async def test_a_remove_takes_an_invalid_file_beside_another_invalid_file(
    manifests, druks_db, tmp_path
):
    await Account.get_or_create(druks_db, "admin@example.com")
    (manifests / "half-a-file.yaml").write_text("kind: Workflow\nname: half-a-file\n")
    (manifests / "no-yaml.yaml").write_text("kind: Workflow\nsteps: [\n")

    async with asgi_client(header_app(tmp_path)) as client:
        removed = await client.delete("/api/workflows/files/no-yaml.yaml", headers=ADMIN)

    assert removed.status_code == 204
    assert [path.name for path in manifests.iterdir()] == ["half-a-file.yaml"]
