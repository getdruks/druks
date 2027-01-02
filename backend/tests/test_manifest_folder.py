"""The manifest files of a release: how Druks reads each one, what a page may do with it, and
how each refusal reads."""

import sys
from pathlib import Path

import pytest
from conftest import IDENTITY_HEADER, header_app, install_manifests, read_installed
from druks.accounts.models import Account
from druks.apps import loader
from druks.catalog import Catalog
from druks.catalog.files import FOLDER, FileSet
from druks.manifests.check import check_manifests
from druks.manifests.exceptions import ManifestError, Refusal
from druks.manifests.files import AgentFile, ManifestFile
from druks.manifests.release_files import ReleaseFiles
from druks.manifests.workflow_pages import list_files_to_fix
from druks.services import Service, auth
from druks.testing import asgi_client, seed_run
from test_agent_files import agent_file
from test_disabled_apps_and_services import (  # noqa: F401 -- a fixture
    unloaded_services,
)
from test_workflow_files import (  # noqa: F401 -- mailgun is a fixture
    ADMIN,
    BOUNCES,
    HELLO,
    SCAN,
    SWEEP,
    mailgun,
    read_page_as,
    save_file,
)


def test_one_refusal_of_each_form_keeps_its_text_and_its_order(tmp_path):
    folder = tmp_path / "manifests"
    files = {
        "a.md": agent_file("one", "One"),
        "b.md": agent_file("two", "Two"),
        "name.yaml": SCAN.replace("name: osv-scan-deps", "name: |\n  Scan Deps"),
        "line.yaml": "kind: Workflow\nsteps: [\n",
        "c.md": agent_file("one", "One again"),
        "kind.yaml": "kind: Foo\n",
        "d.md": agent_file("two", "Two again"),
        "keys.md": "Only text.\n",
    }
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    paths = [tmp_path / name for name in files]

    with pytest.raises(ManifestError) as refused:
        check_manifests([*paths, tmp_path / "gone.yaml"], installation=folder)

    a, b, name, line, c, kind, d, keys = paths
    ones = f"More than one file names the agent 'one': {a}, {c}. Keep only one file."
    twos = f"More than one file names the agent 'two': {b}, {d}. Keep only one file."
    assert str(refused.value).splitlines() == [
        f"{folder}: The folder does not exist.",
        f"{name}: name: 'Scan Deps",
        f"{name}: ' is not a pool name. Use at least two lowercase words with hyphens between "
        "them, such as wrangler-deploy-repo.",
        f"{line}: line 3: expected the node content, but found '<stream end>'",
        f"{kind}: kind: Write App, Workflow, Step, Service or Watcher.",
        f"{keys}: Start and end the keys of the Agent file with a line of three hyphens.",
        f"{tmp_path / 'gone.yaml'}: No such file or directory",
        f"{a}: {ones}",
        f"{c}: {ones}",
        f"{b}: {twos}",
        f"{d}: {twos}",
    ]


@pytest.mark.parametrize(
    ("text", "kind", "can_repair"),
    [
        # Nothing says the kind, so an admin can put a right file in its place.
        ("steps: [\n", None, True),
        ("kind: Workflow\nsteps: [\n", "Workflow", True),
        ("kind: Foo\nname: osv-scan-deps\n", "Foo", False),
        ("kind: Agent\nname: osv-scan-deps\n", "Agent", False),
    ],
)
async def test_a_page_repairs_or_removes_a_broken_file_unless_it_gives_another_kind(
    manifests, druks_db, tmp_path, text, kind, can_repair
):
    await Account.get_or_create(druks_db, "admin@example.com")
    file = manifests / "scan.yaml"
    address = "/api/workflows/files/scan.yaml"

    async with asgi_client(header_app(tmp_path)) as client:
        file.write_text(text)
        await install_manifests(manifests)
        opened = (await client.get(address, headers=ADMIN)).json()
        saved = await save_file(client, "scan.yaml", SCAN)
        await install_manifests(manifests)
        removed = await client.delete(address, headers=ADMIN)

    installed = await read_installed()
    assert (opened["text"], opened["kind"]) == (text, kind)
    if can_repair:
        assert (saved.status_code, removed.status_code, installed) == (200, 200, {})
    else:
        refusals = [answer.json()["detail"] for answer in (saved, removed)]
        assert refusals == [
            f"kind: Druks cannot edit a {kind} file here. Install the changed file with "
            "`druks apps install`.",
            "kind: Delete only a Workflow file here.",
        ]
        assert installed == {"scan.yaml": text}


async def test_a_page_removes_a_broken_copy_of_a_watcher_that_hides_its_kind(
    manifests,
    druks_db,
    mailgun,  # noqa: F811
    tmp_path,
):
    await Account.get_or_create(druks_db, "admin@example.com")
    api = header_app(tmp_path)
    file = manifests / "mailgun-watch-bounces.yaml"
    file.write_text(BOUNCES)
    (manifests / "scan.yaml").write_text(
        SCAN.replace("onDemand: true", "onEvent: {mailgun.bounced: {}}")
    )
    loader.load_installed_apps()
    file.write_text("watches: [\n")
    await install_manifests(manifests)

    async with asgi_client(api) as client:
        rows = (await client.get("/api/workflows/watchers", headers=ADMIN)).json()
        opened = await client.get(f"/api/workflows/files/{file.name}", headers=ADMIN)
        removed = await client.delete(f"/api/workflows/files/{file.name}", headers=ADMIN)

    # A list finds the watcher that Druks runs by the name of the file. The file alone does not
    # give its kind, so a page can remove it.
    # The services that another test registered have their own watchers in the list.
    [row] = [row for row in rows if row["name"] == "mailgun-watch-bounces"]
    assert (row["file"], row["state"]) == (file.name, "changed")
    assert opened.json()["kind"] is None
    assert removed.status_code == 200
    assert file.name not in await read_installed()


async def test_the_editor_gets_each_refusal_with_its_key_its_line_and_its_file(manifests, druks_db):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    scan = manifests / "scan.yaml"
    scan.write_text(SCAN)
    await install_manifests(manifests)

    async def check(text, file=None):
        async with read_page_as(admin) as client:
            answer = await client.post(
                "/api/workflows/files/check", json={"text": text, "file": file}
            )
        return [(one["path"], one["line"], one["message"]) for one in answer.json()["problems"]]

    step = SCAN.replace('run: "true"', "uses: no-such-step")
    [(path, line, message)] = await check(step, scan.name)
    assert (path, line) == ("steps.0.uses", 8)
    assert message.startswith("steps.0.uses: 'no-such-step' names no Step file")
    assert await check("steps: [\n") == [
        (None, 2, "line 2: expected the node content, but found '<stream end>'")
    ]
    assert await check(SCAN.replace("osv-scan-deps", "osv-scan-repos"), scan.name) == [
        (
            "name",
            3,
            "name: The file scan.yaml holds the workflow 'osv-scan-deps'. Write 'name: "
            "osv-scan-deps'.",
        )
    ]
    assert await check(HELLO, scan.name) == [
        ("kind", 2, "kind: The file scan.yaml has the kind 'Workflow'. Keep this kind.")
    ]
    (manifests / "half.yaml").write_text("steps: [\n")
    (manifests / "stops.yaml").write_text(
        SCAN.replace("osv-scan-deps", "stop-it").replace("steps:", "stops:")
    )
    await install_manifests(manifests)
    # Another file keeps the problem that it has already.
    assert await check(SCAN, scan.name) == []


async def test_a_member_reads_which_steps_are_step_files(manifests, druks_db, tmp_path):
    await Account.get_or_create(druks_db, "admin@example.com")
    await Account.get_or_create(druks_db, "member@example.com")
    api = header_app(tmp_path)
    (manifests / "sweep.yaml").write_text(
        SWEEP.replace('onSchedule: "0 3 * * *"', "onDemand: true")
        + "  - {name: scan, uses: osv-scan-deps}\n"
    )
    (manifests / "hello.yaml").write_text(HELLO)
    (manifests / "scan.yaml").write_text(SCAN)
    loader.load_installed_apps()
    await install_manifests(manifests)

    async with asgi_client(api) as client:
        client.headers[IDENTITY_HEADER] = "member@example.com"
        page = (await client.get("/api/workflows/nightly-sweep-repos")).json()
        unknown = await client.get("/api/workflows/say-hello-once")

    assert (page["file"], page["state"], page["problems"]) == (None, "loaded", [])
    assert page["stepFiles"] == ["say-hello-once"]
    assert unknown.status_code == 404


async def test_only_a_workflow_file_with_a_name_gives_a_duplicate(manifests, druks_db, tmp_path):
    await Account.get_or_create(druks_db, "admin@example.com")
    texts = {
        "step.yaml": HELLO,
        "nameless.yaml": "kind: Workflow\nsteps: []\n",
        "broken.yaml": f"{SCAN}when: [\n",
        "alias.yaml": "title: &title osv-scan\nkind: Workflow\nname: *title\n",
    }

    answers = []
    async with asgi_client(header_app(tmp_path)) as client:
        for name, text in texts.items():
            (manifests / name).write_text(text)
            await install_manifests(manifests)
            answer = await client.get(
                f"/api/workflows/files/{name}",
                params={"duplicate": True},
                headers=ADMIN,
            )
            answers.append((answer.status_code, answer.json()["detail"]))

    assert answers == [
        (422, "Select a Workflow file with a name."),
        (422, "Select a Workflow file with a name."),
        (422, "Fix the YAML before you duplicate the workflow."),
        (422, "Write the value of 'name' here. Remove its alias."),
    ]


async def test_the_check_names_the_file_that_has_the_name_with_no_path_of_the_server(
    manifests, druks_db
):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    (manifests / "scan.yaml").write_text(SCAN)
    await install_manifests(manifests)

    async with read_page_as(admin) as client:
        answer = await client.post("/api/workflows/files/check", json={"text": SCAN, "file": None})

    [problem] = answer.json()["problems"]
    assert (problem["path"], problem["line"]) == ("name", 3)
    assert problem["message"].startswith("name: The name 'osv-scan-deps' is taken by scan.yaml. ")


async def test_the_editor_gets_the_line_of_a_key_with_a_space(manifests, druks_db):
    admin = await Account.get_or_create(druks_db, "admin@example.com")

    async with read_page_as(admin) as client:
        answer = await client.post(
            "/api/workflows/files/check", json={"text": f"{SCAN}on demand: true\n", "file": None}
        )

    assert answer.json()["problems"] == [
        {
            "path": "on demand",
            "line": SCAN.count("\n") + 1,
            "message": "on demand: The format has no key 'on demand' here. Remove the key, or "
            "correct its name.",
        }
    ]


def test_a_page_names_the_file_of_a_service_with_no_path_of_the_server():
    path = Path("/srv/druks/services/gmail/watchers/gmail-new-emails.yaml")
    refusal = Refusal("The holder is scan.yaml.", key="name", path=path)

    assert str(refusal) == f"{path}: name: The holder is scan.yaml."
    assert refusal.page_text == "gmail-new-emails.yaml: name: The holder is scan.yaml."


async def test_a_request_reads_each_file_of_the_release_once_at_most(
    manifests,
    druks_db,
    mailgun,  # noqa: F811
    monkeypatch,
):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    (manifests / "hello.yaml").write_text(HELLO)
    (manifests / "sweep.yaml").write_text(SWEEP)
    (manifests / "watch.yaml").write_text(BOUNCES)
    loader.load_installed_apps()
    await install_manifests(manifests)
    run = await seed_run(
        druks_db, kind="nightly-sweep-repos", account_id=admin.id, state="finished"
    )
    reads = []
    read = ManifestFile.of_source

    def count_read(source):
        if source.origin == FOLDER:
            reads.append(source.file_name)
        return read(source)

    monkeypatch.setattr(ManifestFile, "of_source", count_read)
    every_file = ["hello.yaml", "sweep.yaml", "watch.yaml"]
    page = "/api/workflows/nightly-sweep-repos"
    async with read_page_as(admin) as client:
        for path, expected in [
            (page, every_file),
            (f"{page}/runs?before={run.id}", []),
            ("/api/workflows/files/sweep.yaml", ["sweep.yaml"]),
            ("/api/workflows/map", every_file),
        ]:
            reads.clear()
            assert (await client.get(path)).status_code == 200
            assert sorted(reads) == expected
        reads.clear()
        checked = await client.post(
            "/api/workflows/files/check", json={"text": SWEEP, "file": "sweep.yaml"}
        )
    assert checked.json()["stepFiles"] == ["say-hello-once"]
    assert sorted(reads) == every_file

    reads.clear()
    await list_files_to_fix(druks_db, admin)
    assert sorted(reads) == every_file


@pytest.mark.parametrize(
    ("copy", "state", "used"),
    [
        ("a.yaml", "loaded", "Step:say-hello-once"),
        ("z.yaml", "changed", "Workflow:say-hello-once"),
    ],
)
async def test_the_later_of_two_files_of_one_name_counts_on_the_pages(
    manifests, druks_db, copy, state, used
):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    (manifests / "hello.yaml").write_text(HELLO)
    (manifests / "sweep.yaml").write_text(SWEEP)
    loader.load_installed_apps()
    (manifests / copy).write_text(SCAN.replace("osv-scan-deps", "say-hello-once"))
    await install_manifests(manifests)

    async with read_page_as(admin) as client:
        sweep = (await client.get("/api/workflows/nightly-sweep-repos")).json()
        parts = (await client.get("/api/workflows/map")).json()

    assert sweep["state"] == state
    [workflow] = parts["Workflow:nightly-sweep-repos"]["workflows"]
    assert used in workflow["steps"].values()


async def test_a_file_with_an_empty_kind_is_not_the_workflow_that_druks_runs(manifests, druks_db):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    (manifests / "scan.yaml").write_text(SCAN)
    loader.load_installed_apps()
    (manifests / "scan.yaml").write_text("kind:\nname: osv-scan-deps\n")
    await install_manifests(manifests)

    async with read_page_as(admin) as client:
        [row] = (await client.get("/api/workflows")).json()["workflows"]
        opened = (await client.get("/api/workflows/files/scan.yaml")).json()
        parts = (await client.get("/api/workflows/map")).json()

    assert (row["file"], row["state"]) == (None, "removed")
    assert (opened["kind"], opened["name"]) == ("", "osv-scan-deps")
    assert parts["Workflow:osv-scan-deps"]["file"] == "scan.yaml"


def test_an_agent_can_have_the_name_of_a_workflow(tmp_path):
    (tmp_path / "scan.yaml").write_text(SCAN)
    (tmp_path / "scan.md").write_text(agent_file("osv-scan-deps", "Scanner"))
    paths = [tmp_path / "scan.md", tmp_path / "scan.yaml"]

    checked = check_manifests(paths)

    assert {path: checked[path].kind for path in paths} == dict(
        zip(paths, ("Agent", "Workflow"), strict=True)
    )


async def test_a_key_with_a_line_break_is_in_one_refusal(manifests, druks_db):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    path = manifests / "scan.yaml"
    path.write_text(f'{SCAN}"a\\nb": 1\n')
    await install_manifests(manifests)
    rest = "b' here. Remove the key, or correct its name."

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])
    release = await ReleaseFiles.check_all(druks_db, await Catalog.current(druks_db))
    [file] = [file for file in release.files if file.file_name]
    async with read_page_as(admin) as client:
        answer = await client.post("/api/workflows/files/check", json={"text": path.read_text()})

    # The second line has no path, because it is a part of the key.
    assert str(refused.value) == f"{path}: a\nb: The format has no key 'a\n{path}: {rest}"
    assert file.problems == ["a\nb: The format has no key 'a", rest]
    assert answer.json()["problems"][-2:] == [
        {"path": "a\nb", "line": 9, "message": "a\nb: The format has no key 'a"},
        {"path": None, "line": None, "message": rest},
    ]


def test_an_empty_reason_keeps_the_place_of_the_refusal():
    assert Refusal.list_lines("", key="steps.0") == [Refusal("", key="steps.0")]
    assert Refusal.list_lines("One\nTwo", line=3) == [Refusal("One", line=3), Refusal("Two")]


async def test_the_check_of_a_text_leaves_out_the_old_text_of_its_file(manifests, druks_db):
    (manifests / "scan.yaml").write_text(SCAN)
    (manifests / "half.yaml").write_text("steps: [\n")
    await install_manifests(manifests)
    release = ReleaseFiles.of(await FileSet.current(druks_db))
    half, scan = release.get("half.yaml"), release.get("scan.yaml")

    checked = await release.check_text(half, HELLO)
    # The other file keeps the problem that it has already.
    same = await release.check_text(scan, SCAN)

    assert (checked.path, checked.name) == (half.path, "say-hello-once")
    assert (same.path, same.name) == (scan.path, "osv-scan-deps")


async def test_the_editor_gets_one_problem_for_a_name_with_a_line_break(manifests, druks_db):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    # A plain mistake: YAML keeps the end of the line in the name.
    text = SWEEP.replace(
        "{name: hello, uses: say-hello-once}", "name: hello\n    uses: |\n      say-hello-once"
    )

    async with read_page_as(admin) as client:
        answer = await client.post("/api/workflows/files/check", json={"text": text, "file": None})

    assert answer.json()["problems"] == [
        {
            "path": "steps.0.uses",
            "line": 8,
            "message": "steps.0.uses: 'say-hello-once\n' names no Step file and no Workflow file. "
            "Add the file, or correct the name.",
        }
    ]


def test_a_file_says_what_a_page_may_do_with_it(tmp_path):
    """A text that gives no kind is a file to repair. A file of another kind, or one that is no
    text, is the work of an operator."""
    flags = {}
    for start in ("steps: [", "kind:", "kind: Foo", "kind: Agent", "kind: App", "kind: Service"):
        file = ManifestFile.from_text(f"{start}\n")
        flags[start] = (file.can_edit, file.can_remove)
    for text in (SCAN, HELLO, BOUNCES):
        file = ManifestFile.from_text(text)
        flags[file.type_name] = (file.can_edit, file.can_remove)
    (tmp_path / "bytes.yaml").write_bytes(b"\xff")
    file = ManifestFile.load(tmp_path / "bytes.yaml")
    flags["no text"] = (file.can_edit, file.can_remove)

    assert flags == {
        "steps: [": (True, True),
        "kind:": (True, True),
        "kind: Foo": (False, False),
        "kind: Agent": (False, False),
        "kind: App": (False, False),
        "kind: Service": (False, False),
        "Workflow": (True, True),
        "Step": (True, False),
        "Watcher": (False, False),
        "no text": (False, False),
    }


def test_the_class_reads_a_text_with_no_path():
    text = agent_file("release-manager", "Release manager")

    agent = AgentFile.from_text(text)
    other = ManifestFile.from_text(text)

    assert (agent.type_name, agent.name, agent.refusals) == ("Agent", "release-manager", [])
    # YAML takes the second line of hyphens as the start of another document.
    assert (type(other), other.manifest) == (ManifestFile, None)


async def test_a_member_gets_no_page_of_runs_of_a_workflow_that_they_cannot_open(
    manifests, druks_db, tmp_path
):
    await Account.get_or_create(druks_db, "admin@example.com")
    member = await Account.get_or_create(druks_db, "member@example.com")
    api = header_app(tmp_path)
    (manifests / "hello.yaml").write_text(HELLO)
    (manifests / "sweep.yaml").write_text(SWEEP)
    loader.load_installed_apps()
    await install_manifests(manifests)
    run = await seed_run(
        druks_db, kind="nightly-sweep-repos", account_id=member.id, state="finished"
    )

    answers = {}
    async with asgi_client(api) as client:
        for name in ("admin", "member"):
            client.headers[IDENTITY_HEADER] = f"{name}@example.com"
            page = await client.get("/api/workflows/nightly-sweep-repos")
            runs = await client.get(f"/api/workflows/nightly-sweep-repos/runs?before={run.id}")
            answers[name] = (page.status_code, runs.status_code)

    assert answers == {"admin": (200, 200), "member": (404, 404)}


async def test_the_map_links_each_file_to_its_services_and_counts_its_runs(
    manifests,
    druks_db,
    mailgun,  # noqa: F811
):
    class Postbox(Service):
        host = "postbox.example.com"

        class Authentication(auth.Authentication):
            sign_in = auth.SignIn(
                authorization_endpoint="https://postbox.example.com/auth",
                token_endpoint="https://postbox.example.com/token",
                identity_endpoint="https://postbox.example.com/me",
                identity_key="email",
                access={"read": ("mail.read",)},
            )

    admin = await Account.get_or_create(druks_db, "admin@example.com")
    for name, text in {
        "app.yaml": "apiVersion: druks/v1\nkind: App\nname: mail_desk\nrecords:\n"
        "  - {name: Mail, fields: [{name: account, type: postbox, key: true}]}\n",
        "step.yaml": f"{HELLO}inputs: [{{name: account, type: postbox}}]\n"
        "secrets: [mailgun.api_key]\n",
        # The file has a problem: it watches another service than the one of its access. The
        # Map shows both.
        "watch.yaml": BOUNCES.replace("runs:", "access: [postbox.read]\nruns:"),
        "other.yaml": "kind: Foo\nname: foo-bar\n",
    }.items():
        (manifests / name).write_text(text)
    await install_manifests(manifests)
    await seed_run(druks_db, kind="mailgun-watch-bounces", account_id=admin.id)

    async with read_page_as(admin) as client:
        parts = (await client.get("/api/workflows/map")).json()

    files = {
        key: (part["kind"], part["uses"], part["live"])
        for key, part in parts.items()
        if part["file"]
    }
    assert files == {
        "App:mail_desk": ("App", ["Service:postbox"], 0),
        "Step:say-hello-once": ("Step", ["Service:mailgun", "Service:postbox"], 0),
        "Watcher:mailgun-watch-bounces": (
            "Watcher",
            ["Service:mailgun", "Service:postbox"],
            1,
        ),
        # Druks cannot tell what the file is, and an admin can only make a workflow of it.
        "Workflow:foo-bar": ("Workflow", [], 0),
    }


async def test_a_page_names_the_library_that_a_service_of_a_file_needs(
    manifests,
    unloaded_services,  # noqa: F811
    monkeypatch,
):
    # Python then raises the error of a library that is not installed.
    monkeypatch.setitem(sys.modules, "cloudflare", None)
    (manifests / "hello.yaml").write_text(f"{HELLO}secrets: [cloudflare.api_token]\n")

    with pytest.raises(ManifestError) as refused:
        check_manifests([manifests / "hello.yaml"])

    assert [refusal.page_text for refusal in refused.value.refusals] == [
        "hello.yaml: The service 'cloudflare' needs the package 'cloudflare', which is not "
        "installed. Install druks[cloudflare]."
    ]


async def test_a_new_watcher_with_run_is_refused_before_its_file_name(
    manifests,
    druks_db,
    mailgun,  # noqa: F811
    tmp_path,
):
    await Account.get_or_create(druks_db, "admin@example.com")
    (manifests / "mailgun-watch-bounces.yaml").write_text(HELLO)
    await install_manifests(manifests)

    async with asgi_client(header_app(tmp_path)) as client:
        answer = await client.post("/api/workflows/files", json={"text": BOUNCES}, headers=ADMIN)

    assert (answer.status_code, answer.json()["detail"]) == (
        422,
        "run: Druks cannot save a watcher with 'run' here. Write the watcher with 'call', or "
        "install it on the server.",
    )


@pytest.mark.parametrize("line_end", ["\n", "\r\n"])
def test_a_broken_agent_file_is_an_agent_file_with_each_line_end(tmp_path, line_end):
    text = agent_file("release-manager", "Release manager").replace("name:", "no_key: 1\nname:", 1)
    (tmp_path / "release.md").write_bytes(text.replace("\n", line_end).encode())
    (tmp_path / "notes.md").write_text("# Notes\n")

    files = ReleaseFiles.read_folder(tmp_path)

    assert [(file.file_name, bool(file.problems)) for file in files] == [("release.md", True)]
