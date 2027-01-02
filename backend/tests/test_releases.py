import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from conftest import (
    IDENTITY_HEADER,
    admin_account,
    build_in_own_process,
    header_app,
    read_installed,
)
from druks import doctor, registry, testing
from druks.accounts.dependencies import current_account
from druks.accounts.models import Account
from druks.agents.models import Agent
from druks.api.server import app
from druks.apps import loader
from druks.catalog import Catalog, writer
from druks.catalog.enums import MadeWith
from druks.catalog.exceptions import (
    ExportFolderError,
    ReleaseMovedError,
    ReleaseNotFoundError,
)
from druks.catalog.files import FileSet, SourceFile
from druks.catalog.models import (
    CatalogRecord,
    Installation,
    ManifestText,
    Release,
    ReleaseFile,
)
from druks.core.tasks import reap_releases
from druks.durable import Run, engine
from druks.durable.datastructures import Subject
from druks.durable.dbos_state import workflow_status
from druks.durable.exceptions import DefinitionError
from druks.manifests import build, candidate, check, commands, workflow_pages
from druks.manifests.candidate import Candidate
from druks.manifests.constants import NOTE_NAME
from druks.manifests.definitions import Definitions
from druks.manifests.exceptions import (
    BuildFailedError,
    CandidateRefusedError,
    ManifestFolderError,
)
from druks.manifests.files import ManifestFile
from druks.manifests.pointer import HEADER, pointer
from druks.manifests.release_files import ReleaseFiles
from druks.settings import get_settings
from druks.testing import asgi_client, seed_run
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import OperationalError

HELLO = """\
apiVersion: druks/v1
kind: Workflow
name: say-hello
runs: {onDemand: true}
steps: [{name: hello, run: "echo hello"}]
"""
BYE = HELLO.replace("hello", "goodbye")
AGENT = """\
---
apiVersion: druks/v1
kind: Agent
name: release-manager
label: Release manager
description: Looks after each release.
---
Look after the release.
"""


VENDORS = """\
apiVersion: druks/v1
kind: App
name: track_vendors
records:
  - name: Vendor
    fields:
      - {name: title, type: text, key: true}
      - {name: brief, type: markdown}
workflows:
  - name: review
    record: Vendor
    steps: [{name: look, run: "true"}]
"""

# The fixture ``manifests`` reads a folder in place of the release.
read_start = FileSet.__dict__["read_start"]


@pytest.fixture
async def installation(druks_db, manifests, monkeypatch):
    """A database that no start and no install changed, read as a server reads it, and the
    folder of its manifest files."""
    monkeypatch.setattr(Catalog, "current", classmethod(testing._read_current_catalog))
    await druks_db.execute(text("TRUNCATE installation, releases, manifest_texts CASCADE"))
    registry.set_definitions(Definitions.read(FileSet()))
    return manifests


async def get_pointer(session) -> tuple[str | None, str | None, int]:
    row = await session.scalar(select(Installation).execution_options(populate_existing=True))
    return row.current_release, row.previous_release, row.generation


async def list_states(session) -> dict[str, str]:
    return dict((await session.execute(select(Release.id, Release.state))).tuples().all())


async def count(session, model) -> int:
    return await session.scalar(select(func.count()).select_from(model))


def write_file(folder: Path, name: str, content: str) -> Path:
    (folder / name).write_text(content)
    return folder / name


async def install_texts(tmp_path: Path, *, is_whole=False, **texts: str) -> str:
    """Install each text as the file ``<name>.yaml`` and return the id of the release."""
    folder = tmp_path / f"install-{len([*tmp_path.iterdir()])}"
    folder.mkdir()
    for name, content in texts.items():
        (folder / f"{name}.yaml").write_text(content)
    _, release = await ReleaseFiles.install([folder], is_whole=is_whole)
    return release.id


async def test_the_first_start_reads_the_folder_and_the_next_start_does_not(installation, druks_db):
    (installation / "say-hello.yaml").write_text(HELLO)
    (installation / "release-manager.md").write_text(AGENT)
    (installation / "notes.md").write_text("No agent.\n")

    await ReleaseFiles.install_first_folder(installation)

    installed = {"say-hello.yaml": HELLO, "release-manager.md": AGENT}
    assert await read_installed() == installed
    pointer = await get_pointer(druks_db)
    release = await druks_db.get(Release, pointer[0])
    assert (release.made_with, release.parent_id, release.made_by) == ("boot", None, None)
    assert "druks apps install" in (installation / NOTE_NAME).read_text()

    (installation / "say-hello.yaml").write_text(BYE)
    (installation / "release-manager.md").unlink()
    await ReleaseFiles.install_first_folder(installation)

    assert await get_pointer(druks_db) == pointer
    assert await read_installed() == installed


async def test_a_folder_that_comes_after_the_first_start_is_read_until_someone_installs(
    installation, druks_db, tmp_path
):
    await ReleaseFiles.install_first_folder(tmp_path / "absent")
    await ReleaseFiles.install_first_folder(installation)
    await writer.install(druks_db, app)
    (installation / "say-hello.yaml").write_text(HELLO)
    await ReleaseFiles.install_first_folder(installation)
    assert await read_installed() == {"say-hello.yaml": HELLO}

    await druks_db.execute(text("TRUNCATE installation, releases CASCADE"))
    await install_texts(tmp_path, goodbye=BYE)
    await ReleaseFiles.install_first_folder(installation)
    assert await read_installed() == {"goodbye.yaml": BYE}


async def test_the_first_start_keeps_a_wrong_agent_file_and_says_why_its_agent_does_not_load(
    installation, druks_db
):
    wrong = AGENT.replace("description:", "describes:").replace("release-manager", "scout")
    given = {
        "say-hello.yaml": HELLO,
        "scout.md": wrong,
        "one.md": AGENT,
        "two.md": AGENT.replace("each release", "a release"),
    }
    for name, content in given.items():
        (installation / name).write_text(content)

    await ReleaseFiles.install_first_folder(installation)

    assert await read_installed() == given
    problems = {
        file.file_name: file.problems for file in await ReleaseFiles.list_agent_files(druks_db)
    }
    assert problems.keys() == {"scout.md", "one.md", "two.md"}
    assert any(line.startswith("describes: ") for line in problems["scout.md"])
    assert "'release-manager': one.md, two.md" in problems["one.md"][0]
    assert problems["one.md"] == problems["two.md"]


async def test_the_folder_stays_unread_while_druks_cannot_load_for_another_reason(
    installation, druks_db, monkeypatch
):
    async def fail(self):
        return build.Build(error="druks.toml configures the app 'nope'.")

    (installation / "say-hello.yaml").write_text(HELLO)
    with monkeypatch.context() as patched:
        patched.setattr(Candidate, "_build", fail)
        with pytest.raises(BuildFailedError, match="configures the app 'nope'"):
            await ReleaseFiles.install_first_folder(installation)
    assert not await count(druks_db, Release)

    await ReleaseFiles.install_first_folder(installation)
    assert await read_installed() == {"say-hello.yaml": HELLO}


async def test_a_refused_first_folder_installs_no_file_and_shows_each_problem(
    installation, druks_db
):
    wrong = HELLO.replace("steps:", "stops:")
    (installation / "say-hello.yaml").write_text(wrong)
    (installation / "say-goodbye.yaml").write_text(BYE)

    await ReleaseFiles.install_first_folder(installation)

    assert not await read_installed()
    assert not (installation / NOTE_NAME).exists()
    [refused] = await druks_db.scalars(select(Release).where(Release.state == "refused"))
    assert any(line.startswith("stops: ") for line in refused.problems["say-hello.yaml"])
    # The start goes on, with no file.
    registry.set_definitions(Definitions.read(FileSet()))
    await writer.install(druks_db, app)
    await druks_db.commit()
    shown = await workflow_pages.list_files_to_fix(
        druks_db, await Account.get_or_create(druks_db, "admin@example.com")
    )
    assert [each.file_name for each in shown] == ["say-hello.yaml"]

    # A run from before this release, whose workflow is in the folder, waits for the correction.
    await start_runs(druks_db, None, {"run_id": "waiting", "state": "running"})
    await druks_db.execute(
        workflow_status.update()
        .where(workflow_status.c.workflow_uuid == "waiting")
        .values(attributes={"fingerprint": "the file of the folder"})
    )
    assert not await Run.adopt_release(druks_db, "waiting", "say-hello")

    # A later start does not try again. The command does.
    (installation / "say-hello.yaml").write_text(HELLO)
    await ReleaseFiles.install_first_folder(installation)
    assert not await read_installed()
    await ReleaseFiles.install([installation], is_whole=False)

    assert await read_installed() == {"say-hello.yaml": HELLO, "say-goodbye.yaml": BYE}
    await druks_db.refresh(refused)
    assert not await Release.get_refused_folder(druks_db)
    # From now on the file is another one than the run started on.
    await pointer.follow()
    with pytest.raises(DefinitionError, match="The file of the workflow changed"):
        await Run.adopt_release(druks_db, "waiting", "say-hello")


async def list_shown(session) -> dict[str, list[str]]:
    """The files that the Inbox shows to an admin, with their problems."""
    await session.commit()
    admin = await Account.get_or_create(session, "admin@example.com")
    found = await workflow_pages.list_files_to_fix(session, admin)
    return {file.path.name: file.problems for file in found}


async def test_an_operator_corrects_a_refused_first_folder_one_file_at_a_time(
    installation, druks_db
):
    wrong_agent = AGENT.replace("label: Release manager\n", "")
    given = {
        "say-hello.yaml": HELLO.replace("steps:", "stops:"),
        "say-goodbye.yaml": BYE.replace("steps:", "stops:"),
        "track-vendors.yaml": VENDORS,
        "release-manager.md": wrong_agent,
    }
    for name, content in given.items():
        (installation / name).write_text(content)
    await druks_db.commit()
    await ReleaseFiles.install_first_folder(installation)

    # A wrong Agent file never stopped a start. Without the file its agent would lose it.
    assert await read_installed() == {"release-manager.md": wrong_agent}
    registry.set_definitions(Definitions.read(await FileSet.current(druks_db)))
    await writer.install(druks_db, app)
    assert (await list_shown(druks_db)).keys() == {
        "say-hello.yaml",
        "say-goodbye.yaml",
        "release-manager.md",
    }
    for run_id, kind in (("bye", "say-goodbye"), ("review", "track_vendors.review")):
        await start_runs(druks_db, None, {"run_id": run_id, "kind": kind, "state": "running"})
        await druks_db.execute(
            workflow_status.update()
            .where(workflow_status.c.workflow_uuid == run_id)
            .values(attributes={"fingerprint": "the file of the folder"})
        )

    (installation / "say-hello.yaml").write_text(HELLO)
    with pytest.raises(CandidateRefusedError) as refused:
        await ReleaseFiles.install([installation], is_whole=False)
    assert {line.partition(": ")[0] for line in str(refused.value).splitlines()} == {
        "say-goodbye.yaml"
    }
    await ReleaseFiles.install([installation / "say-hello.yaml"], is_whole=False)

    # The other files still wait, and so do the live runs of their workflows.
    assert (await list_shown(druks_db)).keys() == {"say-goodbye.yaml", "release-manager.md"}
    assert not await Run.adopt_release(druks_db, "bye", "say-goodbye")

    (installation / "say-goodbye.yaml").write_text(BYE)
    _, release = await ReleaseFiles.install([installation], is_whole=False)

    assert release.problems == {"release-manager.md": ["label: Field required"]}
    assert await read_installed() == given | {"say-hello.yaml": HELLO, "say-goodbye.yaml": BYE}
    assert (await list_shown(druks_db)).keys() == {"release-manager.md"}
    # A file that someone installed and removed waits for nothing.
    editor = await Account.get_or_create(druks_db, "editor@example.com")
    await druks_db.commit()
    await ReleaseFiles.remove("say-hello.yaml", editor)
    assert (await list_shown(druks_db)).keys() == {"release-manager.md"}
    assert not await Release.get_refused_folder(druks_db)


async def test_an_install_of_the_whole_forgets_the_other_files_of_a_refused_first_folder(
    installation, druks_db, tmp_path
):
    (installation / "say-hello.yaml").write_text(HELLO.replace("steps:", "stops:"))
    (installation / "say-goodbye.yaml").write_text(BYE)
    await ReleaseFiles.install_first_folder(installation)
    assert await Release.get_refused_folder(druks_db)
    await druks_db.commit()

    await install_texts(tmp_path, is_whole=True, goodbye=BYE)

    assert not await Release.get_refused_folder(druks_db)
    await ReleaseFiles.install_first_folder(installation)
    assert await read_installed() == {"goodbye.yaml": BYE}


async def test_a_release_of_init_db_installs_again_from_its_export(
    installation, druks_db, tmp_path
):
    given = {
        "say-hello.yaml": HELLO,
        "release-manager.md": AGENT.replace("label: Release manager\n", ""),
        # Two files of one agent, which Druks loads neither of.
        "one.md": AGENT.replace("release-manager", "scout"),
        "two.md": AGENT.replace("release-manager", "scout"),
    }
    for name, content in given.items():
        (installation / name).write_text(content)
    await ReleaseFiles.install_first_folder(installation)
    first = await FileSet.current(druks_db)
    await druks_db.commit()
    exported = tmp_path / "exported"
    await commands.print_export(exported, None)

    _, same = await ReleaseFiles.install([exported], is_whole=True)
    assert same.id == first.release_id

    # The way back to an older release, and the way to remove a file.
    await install_texts(tmp_path, goodbye=BYE)
    _, back = await ReleaseFiles.install([exported], is_whole=True)
    assert back.id != first.release_id
    assert back.files_digest == first.digest
    assert back.problems.keys() == given.keys() - {"say-hello.yaml"}
    (exported / "say-hello.yaml").unlink()
    await ReleaseFiles.install([exported], is_whole=True)
    assert (await read_installed()).keys() == given.keys() - {"say-hello.yaml"}


def break_shape(text: str) -> str:
    return text.replace("steps:", "stops:")


def break_name(text: str) -> str:
    """The check finds this only when no other file has the wrong shape."""
    return re.sub(r'run: "[^"]*"', "uses: no-such-step", text)


async def install_wrong(session, **texts: str) -> FileSet:
    """Make the files ``<name>.yaml`` the current release with no check, as files that became
    wrong after their install."""
    parent = await FileSet.current(session)
    sources = [
        SourceFile("Workflow", name, f"{name}.yaml", content) for name, content in texts.items()
    ]
    release = await Release.install(
        session, parent.put(sources), parent=parent.release_id, made_with=MadeWith.CLI
    )
    await session.commit()
    return await FileSet.of(session, release.id)


@pytest.mark.parametrize("change", ["remove", "update", "install"])
@pytest.mark.parametrize(
    ("hello", "goodbye"),
    [
        (break_shape, break_shape),
        (break_name, break_name),
        (break_shape, break_name),
        (break_name, break_shape),
    ],
    ids=["shapes", "names", "shape-and-name", "name-and-shape"],
)
async def test_one_of_two_files_that_became_wrong_can_be_corrected_or_removed(
    installation, druks_db, tmp_path, change, hello, goodbye
):
    await writer.install(druks_db, app)
    wrong = {"say-hello": hello(HELLO), "say-goodbye": goodbye(BYE)}
    release = await install_wrong(druks_db, **wrong)
    editor = await Account.get_or_create(druks_db, "editor@example.com")
    await druks_db.commit()

    if change == "remove":
        await ReleaseFiles.remove("say-hello.yaml", editor)
    elif change == "update":
        changed_at = ReleaseFiles.of(release).get("say-hello.yaml").changed_at
        await ReleaseFiles.update("say-hello.yaml", HELLO, changed_at, editor)
    else:
        (tmp_path / "say-hello.yaml").write_text(HELLO)
        await ReleaseFiles.install([tmp_path / "say-hello.yaml"], is_whole=False)

    corrected = {} if change == "remove" else {"say-hello.yaml": HELLO}
    assert await read_installed() == corrected | {"say-goodbye.yaml": wrong["say-goodbye"]}
    current = await druks_db.get(Release, (await get_pointer(druks_db))[0])
    assert current.problems.keys() == {"say-goodbye.yaml"}
    assert (await list_shown(druks_db)).keys() == {"say-goodbye.yaml"}
    # No process can load the release, so it has no catalog until the other file is right.
    described = select(func.count()).select_from(CatalogRecord)
    assert not await druks_db.scalar(described.where(CatalogRecord.release_id == current.id))
    (tmp_path / "say-goodbye.yaml").write_text(BYE)
    _, right = await ReleaseFiles.install([tmp_path / "say-goodbye.yaml"], is_whole=False)
    assert right.problems is None
    assert await druks_db.scalar(described.where(CatalogRecord.release_id == right.id))


@pytest.mark.parametrize("wrong", [break_shape, break_name], ids=["shape", "name"])
async def test_a_new_problem_refuses_a_change_beside_a_file_that_became_wrong(
    installation, druks_db, tmp_path, wrong
):
    step = """\
apiVersion: druks/v1
kind: Step
name: greet-a-person
run: "echo hello"
"""
    caller = HELLO.replace('run: "echo hello"', "uses: greet-a-person")
    await writer.install(druks_db, app)
    await install_texts(tmp_path, greet=step, hello=caller)
    await install_wrong(druks_db, **{"say-goodbye": wrong(BYE)})
    pointer = await get_pointer(druks_db)

    async def list_refused(*, is_whole=False, **texts) -> list[str]:
        with pytest.raises(CandidateRefusedError) as refused:
            await install_texts(tmp_path, is_whole=is_whole, **texts)
        assert await get_pointer(druks_db) == pointer
        return str(refused.value).splitlines()

    # Only the new problem is a reason, also when the wrong file hides it.
    [line] = await list_refused(sweep=break_name(HELLO.replace("say-hello", "sweep")))
    assert line.startswith("sweep.yaml: ")
    # The file that is wrong already gets one more problem.
    worse = wrong(BYE).replace("runs: {onDemand: true}", "runs: {onDemand: 7}")
    assert all("onDemand" in line for line in await list_refused(**{"say-goodbye": worse}))
    # Nothing has the name of the removed Step file any more.
    kept = {"hello": caller, "say-goodbye": wrong(BYE)}
    [line] = await list_refused(is_whole=True, **kept)
    assert line.startswith("hello.yaml: ") and "greet-a-person" in line


@pytest.mark.parametrize("change", ["remove", "rename"])
async def test_a_change_cannot_take_away_the_name_of_a_wrong_file_that_another_file_uses(
    installation, druks_db, tmp_path, change
):
    step = """\
apiVersion: druks/v1
kind: Step
name: greet-a-person
runs: "echo hello"
"""
    caller = re.sub(r'run: "[^"]*"', "uses: greet-a-person", HELLO)
    await writer.install(druks_db, app)
    await install_wrong(druks_db, **{"greet-a-person": step, "say-hello": caller})
    pointer = await get_pointer(druks_db)
    renamed = step.replace("runs:", "run:").replace("greet-a-person", "greet-a-dog")
    given = {"say-hello": caller} | ({"greet-a-person": renamed} if change == "rename" else {})

    with pytest.raises(CandidateRefusedError) as refused:
        await install_texts(tmp_path, is_whole=True, **given)

    [line] = str(refused.value).splitlines()
    assert line.startswith("say-hello.yaml: ") and "greet-a-person" in line
    assert await get_pointer(druks_db) == pointer


def test_each_file_that_stays_wrong_is_named_once_and_not_the_file_that_uses_it():
    """A wrong Agent file stops no start, so the wrong Workflow file behind it has to show."""
    caller = re.sub(r'run: "[^"]*"', "uses: say-goodbye", HELLO)
    agent = AGENT.replace("label: Release manager\n", "")
    files = [
        ManifestFile.from_text(agent, path=Path("release-manager.md")),
        ManifestFile.from_text(
            break_name(HELLO.replace("say-hello", "sweep")), path=Path("sweep.yaml")
        ),
    ]
    _, kept = check.check_change(files, files)
    assert [str(refusal.path) for refusal in kept] == ["release-manager.md", "sweep.yaml"]

    files = [
        ManifestFile.from_text(break_shape(BYE), path=Path("say-goodbye.yaml")),
        ManifestFile.from_text(caller, path=Path("say-hello.yaml")),
    ]
    _, kept = check.check_change(files, files)
    assert {str(refusal.path) for refusal in kept} == {"say-goodbye.yaml"}


async def test_a_file_that_became_wrong_keeps_a_second_problem_out_of_the_way(
    installation, druks_db, tmp_path
):
    """An admin can correct one of the two problems of a file."""
    await writer.install(druks_db, app)
    both = break_shape(HELLO).replace("runs: {onDemand: true}", "runs: {onDemand: 7}")
    await install_wrong(druks_db, **{"say-hello": both})
    half = HELLO.replace("runs: {onDemand: true}", "runs: {onDemand: 7}")

    _, release = await ReleaseFiles.install(
        [write_file(tmp_path, "say-hello.yaml", half)], is_whole=False
    )

    assert await read_installed() == {"say-hello.yaml": half}
    assert all("onDemand" in line for line in release.problems["say-hello.yaml"])


async def test_a_renamed_file_is_a_release_and_its_export_has_the_new_name(
    installation, druks_db, tmp_path, capsys
):
    first = await install_texts(tmp_path, hello=HELLO)
    capsys.readouterr()

    greet = write_file(tmp_path, "greet.yaml", HELLO)
    assert await commands.print_install([greet], is_whole=False) == 0

    renamed = (await get_pointer(druks_db))[0]
    assert renamed != first
    # Nothing runs the name of a file, so nobody has to restart Druks.
    assert capsys.readouterr().out.splitlines() == [
        "Renamed greet.yaml (Workflow say-hello)",
        f"Release {renamed} is current.",
    ]
    await commands.print_export(tmp_path / "exported", None)
    assert [path.name for path in (tmp_path / "exported").iterdir()] == ["greet.yaml"]


async def test_a_process_that_loaded_an_older_release_does_not_start(
    installation, druks_db, tmp_path
):
    first = await install_texts(tmp_path, hello=HELLO)
    registry.set_definitions(Definitions.read(await FileSet.of(druks_db, first)))
    newest = await install_texts(tmp_path, goodbye=BYE)

    with pytest.raises(ReleaseMovedError, match=first):
        await writer.install(druks_db, app)

    assert (await get_pointer(druks_db))[0] == newest


async def test_a_save_that_lost_or_that_druks_cannot_check_changes_nothing(
    installation, druks_db, tmp_path, monkeypatch
):
    await writer.install(druks_db, app)
    await druks_db.commit()
    admin = {IDENTITY_HEADER: "admin@example.com"}
    check_here = Candidate._build

    async def lose(self):
        monkeypatch.setattr(Candidate, "_build", check_here)
        # The command takes no lock of the server.
        await install_texts(tmp_path, goodbye=BYE)
        return await check_here(self)

    async def fail(self):
        return build.Build(error="ImportError: no module named 'acme'")

    async with asgi_client(header_app(tmp_path)) as client:
        for answer in (lose, fail):
            monkeypatch.setattr(Candidate, "_build", answer)
            response = await client.post(
                "/api/workflows/files", json={"text": HELLO}, headers=admin
            )
            if answer is lose:
                assert response.status_code == 409
                assert "is no longer current. Nothing changed." in response.json()["detail"]
            else:
                assert response.status_code == 500
                assert "no module named 'acme'" in response.json()["detail"]
            # The test has one connection, so the refused request takes back the install of the
            # command too.
            assert "say-hello.yaml" not in await read_installed()


async def test_a_process_goes_only_forward_to_the_release_that_someone_installs(
    installation, druks_db, tmp_path
):
    async def read_current() -> str:
        await druks_db.commit()
        return (await Catalog.current(druks_db)).release_id

    loader.load_installed_apps()
    first = await writer.install(druks_db, app)
    registry.set_definitions(Definitions.read(await FileSet.of(druks_db, first.id)))
    newest = await install_texts(tmp_path, hello=HELLO)
    assert await read_current() == first.id
    assert not registry.get_workflow("say-hello")

    await pointer.follow()

    assert await read_current() == newest
    assert pointer.generation == (await get_pointer(druks_db))[2]
    hello = registry.get_workflow("say-hello")
    assert hello

    # A second notification of one install reads the same row.
    await pointer.follow()
    assert registry.get_workflow("say-hello") is hello
    # A slow read of an older row moves nothing back.
    await install_texts(tmp_path, goodbye=BYE)
    pointer.generation += 2
    await pointer.follow()
    assert await read_current() == newest


async def test_a_release_with_another_app_file_waits_for_a_start(
    installation, druks_db, tmp_path, caplog, monkeypatch
):
    # This process describes only the App files that it loaded.
    monkeypatch.setattr(Candidate, "_build", build_in_own_process)
    loader.load_installed_apps()
    first = await writer.install(druks_db, app)
    registry.set_definitions(Definitions.read(await FileSet.of(druks_db, first.id)))
    await install_texts(tmp_path, vendors=VENDORS)

    await pointer.follow()
    await pointer.follow()

    assert registry.get_definitions().release_id == first.id
    waiting = [
        each.message for each in caplog.records if "does not run the release" in each.message
    ]
    assert len(waiting) == 1
    assert "An App file changed. Run `druks init-db`, then restart Druks." in waiting[0]
    # A later change of another file holds the App file too.
    await install_texts(tmp_path, hello=HELLO)
    await pointer.follow()
    assert not registry.get_workflow("say-hello")

    # A release whose App files are those of the process again is one that it can run.
    files = (await FileSet.current(druks_db)).files
    (tmp_path / "back").mkdir()
    for file in files:
        if file.kind == "Workflow":
            (tmp_path / "back" / file.file_name).write_text(file.text)
    await ReleaseFiles.install([tmp_path / "back"], is_whole=True)
    await pointer.follow()
    assert registry.get_workflow("say-hello")


async def test_a_save_moves_its_process_before_it_answers(
    installation, druks_db, tmp_path, monkeypatch
):
    await Account.get_or_create(druks_db, "admin@example.com")
    await writer.install(druks_db, app)
    await druks_db.commit()
    await pointer.follow()
    before = pointer.generation
    admin = {IDENTITY_HEADER: "admin@example.com"}
    address = "/api/workflows/files/say-hello.yaml"

    async with asgi_client(header_app(tmp_path)) as client:
        created = await client.post("/api/workflows/files", json={"text": HELLO}, headers=admin)
        assert created.status_code == 201, created.text
        # The answer names the release that the next request needs.
        assert created.headers[HEADER] == str(before + 1)
        assert registry.get_workflow("say-hello")
        shown = (await client.get("/api/workflows/say-hello", headers=admin)).json()
        assert shown["state"] == "loaded"

        opened = (await client.get(address, headers=admin)).json()
        wrong = {"text": HELLO.replace("steps:", "stops:"), "changedAt": opened["changedAt"]}
        refused = await client.put(address, json=wrong, headers=admin)
        assert refused.status_code == 422, refused.text
        assert refused.headers[HEADER] == str(before + 1)

        removed = await client.delete(address, headers=admin)
        assert removed.headers[HEADER] == str(before + 2)
        assert not registry.get_workflow("say-hello")

    # The worker reads the row when web names a later release. web believes no client.
    await install_texts(tmp_path, goodbye=BYE)
    newer = admin | {HEADER: str(before + 3)}
    monkeypatch.setattr("druks.manifests.pointer.converge", converge := AsyncMock())
    async with asgi_client(header_app(tmp_path)) as client:
        answer = await client.get("/api/workflows", headers=newer)
        assert answer.headers[HEADER] == str(before + 2)
        monkeypatch.setattr(engine, "_initialized", True)
        for _ in range(2):
            answer = await client.get("/api/workflows", headers=newer)
            assert answer.headers[HEADER] == str(before + 3)
    converge.assert_awaited_once_with()


async def test_the_second_of_two_saves_from_one_release_changes_nothing(installation, druks_db):
    await writer.install(druks_db, app)
    parent = await FileSet.current(druks_db)
    first = parent.put([SourceFile("Workflow", "say-hello", "say-hello.yaml", HELLO)])
    second = parent.put([SourceFile("Workflow", "say-goodbye", "say-goodbye.yaml", BYE)])
    await Candidate(parent, first, MadeWith.API).install()
    pointer = await get_pointer(druks_db)
    counts = [await count(druks_db, each) for each in (Release, ManifestText, CatalogRecord)]

    with pytest.raises(ReleaseMovedError) as lost:
        await Candidate(parent, second, MadeWith.API).install()

    assert str(lost.value).startswith(f"Release {parent.release_id} is no longer current.")
    assert await get_pointer(druks_db) == pointer
    assert await read_installed() == {"say-hello.yaml": HELLO}
    assert counts == [
        await count(druks_db, each) for each in (Release, ManifestText, CatalogRecord)
    ]


async def test_a_refused_install_keeps_its_problems_and_changes_nothing_else(
    installation, druks_db, tmp_path
):
    await install_texts(tmp_path, hello=HELLO)
    pointer = await get_pointer(druks_db)
    counts = [await count(druks_db, each) for each in (ReleaseFile, ManifestText, CatalogRecord)]

    with pytest.raises(CandidateRefusedError) as refused:
        await install_texts(
            tmp_path, goodbye=BYE, sweep=BYE.replace('run: "echo goodbye"', "uses: no-such-step")
        )

    [release] = await druks_db.scalars(select(Release).where(Release.state == "refused"))
    assert (release.parent_id, release.made_with) == (pointer[0], "cli")
    assert not release.files_digest
    lines = [
        f"{name}: {line}" if name else line
        for name, problems in release.problems.items()
        for line in problems
    ]
    assert lines == str(refused.value).splitlines()
    assert lines
    assert await get_pointer(druks_db) == pointer
    assert counts == [
        await count(druks_db, each) for each in (ReleaseFile, ManifestText, CatalogRecord)
    ]


async def test_an_install_adds_its_files_to_the_others_and_only_replaces_them_all(
    installation, druks_db, tmp_path
):
    first = await install_texts(tmp_path, hello=HELLO)
    second = await install_texts(tmp_path, goodbye=BYE)
    # The same workflow in a file of another name takes the place of the first file.
    changed = HELLO.replace("echo hello", "echo hi")
    third = await install_texts(tmp_path, greet=changed)

    assert await read_installed() == {"goodbye.yaml": BYE, "greet.yaml": changed}
    assert await get_pointer(druks_db) == (third, second, 3)
    assert (await druks_db.get(Release, second)).parent_id == first
    # The release before keeps its own files.
    assert {each.file_name for each in (await FileSet.of(druks_db, second)).own_files} == {
        "hello.yaml",
        "goodbye.yaml",
    }

    # The same files make no release.
    assert await install_texts(tmp_path, greet=changed) == third
    await install_texts(tmp_path, is_whole=True, goodbye=BYE)
    assert await read_installed() == {"goodbye.yaml": BYE}


@pytest.mark.parametrize(
    ("given", "refusal"),
    [
        ({"a.yaml": HELLO.encode("utf-16")}, "a.yaml: "),
        (
            {"a.md": AGENT.encode(), "b.md": AGENT.encode()},
            "release-manager",
        ),
        ({"one/a.yaml": HELLO.encode(), "two/a.yaml": BYE.encode()}, "a.yaml: Two of the files"),
        ({"a.yaml": HELLO.encode(), "b.yaml": HELLO.encode()}, "say-hello"),
    ],
    ids=["no-text", "two-agents", "two-files-of-one-name", "two-workflows"],
)
async def test_an_install_refuses_files_that_one_release_cannot_hold(
    installation, druks_db, tmp_path, given, refusal
):
    await writer.install(druks_db, app)
    pointer = await get_pointer(druks_db)
    folder = tmp_path / "given"
    for name, content in given.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(content)

    with pytest.raises(CandidateRefusedError) as refused:
        await ReleaseFiles.install(
            sorted({path.parent for path in folder.rglob("*.*")}), is_whole=False
        )

    assert refusal in str(refused.value)
    assert await get_pointer(druks_db) == pointer


@pytest.mark.parametrize(
    ("name", "refusal"),
    [
        ("https://github.com/o/r", "clone it, then give its folder"),
        ("empty", "has no manifest file"),
        ("notes.txt", "is no manifest file"),
    ],
)
async def test_an_install_names_a_path_that_holds_no_manifest_file(tmp_path, name, refusal):
    (tmp_path / "empty").mkdir()
    (tmp_path / "notes.txt").touch()
    path = Path(name) if name.startswith("https") else tmp_path / name

    with pytest.raises(ManifestFolderError, match=refusal):
        ReleaseFiles.read_paths([path])


async def test_a_release_written_out_and_installed_again_has_the_same_digest(
    installation, druks_db, tmp_path
):
    # A file keeps its line ends, its comments and each other character.
    source = HELLO.replace("\n", "\r\n") + "# ü — a comment\r\n"
    folder = tmp_path / "source"
    folder.mkdir()
    (folder / "say-hello.yaml").write_bytes(source.encode())
    (folder / "release-manager.md").write_text(AGENT)
    await ReleaseFiles.install([folder], is_whole=False)
    before = await FileSet.current(druks_db)

    exported = tmp_path / "exported"
    await commands.print_export(exported, None)
    assert (exported / "say-hello.yaml").read_bytes() == source.encode()
    assert sorted(path.name for path in exported.iterdir()) == [
        "release-manager.md",
        "say-hello.yaml",
    ]
    await install_texts(tmp_path, is_whole=True, goodbye=BYE)
    await ReleaseFiles.install([exported], is_whole=True)

    after = await FileSet.current(druks_db)
    assert after.release_id != before.release_id
    digests = [
        (await druks_db.get(Release, each.release_id)).files_digest for each in (before, after)
    ]
    assert digests == [before.digest, before.digest]
    with pytest.raises(ExportFolderError, match="is not an empty folder"):
        await commands.print_export(exported, None)
    with pytest.raises(ReleaseNotFoundError, match="no files of the release absent"):
        await commands.print_export(tmp_path / "other", "absent")


async def test_the_command_says_what_changed_and_lists_each_release(
    installation, druks_db, tmp_path, capsys
):
    await writer.install(druks_db, app)
    (tmp_path / "say-hello.yaml").write_text(HELLO)
    assert await commands.print_install([tmp_path / "say-hello.yaml"], is_whole=False) == 0
    first = (await get_pointer(druks_db))[0]
    assert capsys.readouterr().out.splitlines() == [
        "Added say-hello.yaml (Workflow say-hello)",
        f"Release {first} is current.",
        "A running Druks uses it at once.",
    ]
    assert await commands.print_install([tmp_path / "say-hello.yaml"], is_whole=False) == 0
    assert capsys.readouterr().out == f"Nothing changed. Release {first} has these files.\n"

    (tmp_path / "say-hello.yaml").write_text(HELLO.replace("steps:", "stops:"))
    assert await commands.print_install([tmp_path / "say-hello.yaml"], is_whole=False) == 1
    refused = capsys.readouterr().out
    assert refused.startswith(f"Refused. Nothing changed. Release {first} is current.\n\n")
    assert "say-hello.yaml: stops: The format has no key 'stops' here." in refused

    await commands.print_releases()
    listed = capsys.readouterr().out
    lines = [line for line in listed.splitlines() if not line.startswith("    ")]
    assert [line.split()[1] for line in lines] == ["refused", "current", "live"]
    assert "    say-hello.yaml: stops: " in listed


async def test_the_commands_work_before_the_first_release(installation, tmp_path, capsys):
    (tmp_path / "say-hello.yaml").write_text("kind: Workflow\n")

    assert await commands.print_install([tmp_path / "say-hello.yaml"], is_whole=False) == 1
    assert capsys.readouterr().out.startswith(
        "Refused. Nothing changed. There is no release yet.\n\nsay-hello.yaml: "
    )
    await commands.print_releases()
    assert capsys.readouterr().out.split()[1] == "refused"
    with pytest.raises(ReleaseNotFoundError, match="There is no release yet"):
        await commands.print_export(tmp_path / "exported", None)


async def test_a_change_of_an_agent_is_a_release_of_its_editor_with_the_same_catalog(
    installation, druks_db, tmp_path
):
    (tmp_path / "release-manager.md").write_text(AGENT)
    await ReleaseFiles.install([tmp_path / "release-manager.md"], is_whole=False)
    registry.set_definitions(Definitions.read(await FileSet.current(druks_db)))
    await Agent.load_files(druks_db)
    parent = (await get_pointer(druks_db))[0]
    editor = await Account.get_or_create(druks_db, "editor@example.com")
    agent = await druks_db.scalar(select(Agent).where(Agent.slug == "release-manager"))

    await agent.delete(editor)
    await druks_db.flush()

    release = await druks_db.get(Release, (await get_pointer(druks_db))[0])
    assert (release.parent_id, release.made_with, release.made_by) == (parent, "api", editor.id)
    assert not await read_installed()

    async def read_catalog(release_id):
        rows = await druks_db.execute(
            select(CatalogRecord.kind, CatalogRecord.name, CatalogRecord.record)
            .where(CatalogRecord.release_id == release_id)
            .order_by(CatalogRecord.kind, CatalogRecord.name)
        )
        return rows.all()

    assert await read_catalog(release.id) == await read_catalog(parent) != []


# The process of its own takes five seconds.
async def test_a_process_of_its_own_checks_the_files_of_a_candidate(
    installation, druks_db, tmp_path, monkeypatch
):
    monkeypatch.setattr(Candidate, "_build", build_in_own_process)
    release_id = await install_texts(tmp_path, hello=HELLO, vendors=VENDORS)

    # It described what this build declares with the files, for a process with this stamp.
    catalog = await Catalog.of(druks_db, release_id)
    assert catalog.workflows["say-hello"].manifest.steps[0].run == "echo hello"
    assert {"core", "chat"} <= catalog.apps.keys()
    with pytest.raises(CandidateRefusedError) as refused:
        await install_texts(tmp_path, hello=HELLO.replace("steps:", "stops:"), goodbye=BYE)
    assert "hello.yaml: stops: The format has no key 'stops' here." in str(refused.value)
    assert (await get_pointer(druks_db))[0] == release_id

    # A run keeps the workflow of the release that it started on, and a run from before the
    # releases has the one of this process.
    await install_texts(
        tmp_path,
        hello=HELLO.replace("name: hello", "name: greet"),
        vendors=VENDORS.replace("type: markdown}", "type: markdown, hidden: true}"),
    )
    registry.set_definitions(Definitions.read(await FileSet.current(druks_db)))
    await start_runs(druks_db, release_id, {"run_id": "older", "state": "finished"})
    await start_runs(druks_db, None, {"run_id": "before-releases", "state": "finished"})
    await druks_db.commit()

    async def list_steps(run_id):
        run = await druks_db.get(Run, run_id, populate_existing=True)
        workflow = await Catalog.for_run(druks_db, run)
        return [step.name for step in workflow.manifest.steps]

    assert await list_steps("older") == ["hello"]
    assert await list_steps("before-releases") == ["greet"]
    # A field that an admin hid since is hidden on the page of an older run too.
    review = {"run_id": "review", "kind": "track_vendors.review", "state": "finished"}
    await start_runs(druks_db, release_id, review)
    run = await druks_db.get(Run, "review", populate_existing=True)
    records = await Catalog.records_of_run(druks_db, run)
    assert [field.name for field in records["Vendor"].fields if field.is_hidden] == ["brief"]

    # A save in the editor is checked by such a process too.
    editor = await Account.get_or_create(druks_db, "editor@example.com")
    await ReleaseFiles.create(BYE, editor)
    saved = await druks_db.get(Release, (await get_pointer(druks_db))[0])
    assert (saved.made_with, saved.made_by) == ("api", editor.id)
    assert "say-goodbye" in (await Catalog.of(druks_db, saved.id)).workflows
    release_id = (await get_pointer(druks_db))[0]

    with monkeypatch.context() as patched:
        patched.setattr(candidate, "BUILD_TIME_LIMIT", 0)
        with pytest.raises(BuildFailedError, match="took more than 0 seconds"):
            await install_texts(tmp_path, other=BYE.replace("goodbye", "nothing"))
    monkeypatch.setattr(candidate.sys, "executable", "false")
    with pytest.raises(BuildFailedError, match="ended with the exit code 1"):
        await install_texts(tmp_path, other=BYE.replace("goodbye", "nothing"))
    assert (await get_pointer(druks_db))[0] == release_id


async def start_runs(session, release_id: str, *runs: dict) -> None:
    for run in runs:
        await seed_run(session, **{"kind": "say-hello"} | run)
        await session.execute(
            update(Run).where(Run.id == run["run_id"]).values(release_id=release_id)
        )


async def make_old(session, run_id: str) -> None:
    """Move the run to before the 30 days in which a person can start it again."""
    past = datetime.now(UTC) - timedelta(days=31)
    await session.execute(update(Run).where(Run.id == run_id).values(created_at=past))
    await session.execute(
        workflow_status.update()
        .where(workflow_status.c.workflow_uuid == run_id)
        .values(updated_at=int(past.timestamp() * 1000))
    )


async def test_the_reaper_keeps_a_release_that_a_run_can_need_and_removes_the_others(
    installation, druks_db, tmp_path
):
    releases = {}
    for name in ("live", "retryable", "retried", "old", "finished", "unused", "previous", "now"):
        content = HELLO.replace("echo hello", f"echo {name}")
        releases[name] = await install_texts(tmp_path, hello=content)
    with pytest.raises(CandidateRefusedError):
        await install_texts(tmp_path, hello="kind: Workflow\n")

    class Repo(Subject):
        subject_app = "software_factory"

    subject = Repo(id="owner/app")
    await start_runs(druks_db, releases["live"], {"run_id": "live", "state": "running"})
    for name in ("retryable", "retried", "old"):
        run = {"run_id": name, "state": "failed", "subject": subject if name == "retried" else None}
        await start_runs(druks_db, releases[name], run)
    await start_runs(druks_db, releases["finished"], {"run_id": "finished", "state": "finished"})
    # A person starts only the newest run of a subject again.
    newer = {"run_id": "retry", "state": "finished", "subject": subject}
    await start_runs(druks_db, releases["now"], newer)
    await make_old(druks_db, "old")

    async def read_texts():
        # A release also has the watchers of the services that the process knows.
        texts = select(ManifestText.text).where(ManifestText.text.contains("name: say-hello"))
        return set(await druks_db.scalars(texts))

    # The process runs the files of the newest release.
    registry.set_definitions(Definitions.read(await FileSet.current(druks_db)))
    await druks_db.commit()
    await reap_releases._function()

    states = await list_states(druks_db)
    removed = {"retried", "old", "finished", "unused"}
    assert {name: states[release_id] for name, release_id in releases.items()} == {
        name: "removed" if name in removed else "live" for name in releases
    }
    assert sorted(states.values()).count("refused") == 1
    assert await read_texts() == {
        HELLO.replace("echo hello", f"echo {name}") for name in releases.keys() - removed
    }
    for model in (ReleaseFile, CatalogRecord):
        kept = set(await druks_db.scalars(select(model.release_id)))
        assert kept == {releases[name] for name in releases.keys() - removed}


async def test_the_reaper_keeps_the_catalog_of_a_release_that_stays_for_every_build(
    installation, druks_db, tmp_path, monkeypatch
):
    await install_texts(tmp_path, hello=HELLO)
    registry.set_definitions(Definitions.read(await FileSet.current(druks_db)))
    with monkeypatch.context() as other:
        other.setenv("DRUKS_BUILD", "the build of web")
        await writer.install(druks_db, app)
    stamps = select(func.count(CatalogRecord.stamp.distinct()))
    assert await druks_db.scalar(stamps) == 2
    await druks_db.commit()

    await reap_releases._function()

    assert await druks_db.scalar(stamps) == 2


async def test_the_reaper_removes_an_old_refusal_but_not_that_of_a_folder_that_waits(
    installation, druks_db, tmp_path
):
    (installation / "say-hello.yaml").write_text(HELLO.replace("steps:", "stops:"))
    await ReleaseFiles.install_first_folder(installation)
    await writer.install(druks_db, app)
    await druks_db.commit()
    with pytest.raises(CandidateRefusedError):
        await install_texts(tmp_path, old="kind: Workflow\n")
    past = datetime.now(UTC) - timedelta(days=31)
    await druks_db.execute(update(Release).values(created_at=past))
    await druks_db.commit()
    with pytest.raises(CandidateRefusedError):
        await install_texts(tmp_path, new="kind: Workflow\n")

    async def reap() -> list[set[str]]:
        await druks_db.commit()
        await reap_releases._function()
        refused = select(Release).where(Release.state == "refused").order_by(Release.created_at)
        return [set(release.problems) for release in await druks_db.scalars(refused)]

    assert await reap() == [{"say-hello.yaml"}, {"new.yaml"}]
    await install_texts(tmp_path, **{"say-hello": HELLO})
    assert await reap() == [{"new.yaml"}]


async def test_the_reaper_and_a_retry_agree_on_the_run_that_speaks_for_a_subject(
    installation, druks_db, tmp_path
):
    """A workflow whose runs wait in line can have a run at work that is older than the newest
    one. DBOS took it from the queue, so it speaks for the subject."""
    release_id = await install_texts(tmp_path, hello=HELLO)

    class Repo(Subject):
        subject_app = "software_factory"

    subject = Repo(id="owner/app")
    for run_id, state in (("at-work", "running"), ("failed", "failed")):
        run = {"run_id": run_id, "state": state, "subject": subject}
        await start_runs(druks_db, release_id, run)
    await druks_db.execute(
        workflow_status.update()
        .where(workflow_status.c.workflow_uuid == "at-work")
        .values(queue_partition_key="owner/app")
    )
    newest = await install_texts(tmp_path, goodbye=BYE)
    await druks_db.execute(update(Run).where(Run.id == "at-work").values(release_id=newest))
    await druks_db.commit()
    catalog = await Catalog.of(druks_db, newest)

    async def get_latest() -> str:
        found = await Run.get_latest_for_subject(
            druks_db, "software_factory", "repo", "owner/app", kind="say-hello"
        )
        return found.id

    assert await get_latest() == "at-work"
    assert await Run.list_held_releases(druks_db, catalog) == {newest}
    await druks_db.execute(
        workflow_status.update()
        .where(workflow_status.c.workflow_uuid == "at-work")
        .values(status="SUCCESS")
    )
    assert await get_latest() == "failed"
    assert await Run.list_held_releases(druks_db, catalog) == {release_id}


async def test_a_run_whose_release_is_gone_shows_but_does_not_start_again(
    installation, druks_db, tmp_path
):
    newest = HELLO.replace("echo hello", "echo bye")
    (installation / "hello.yaml").write_text(newest)
    loader.load_installed_apps()
    first = await install_texts(tmp_path, hello=HELLO)
    await install_texts(tmp_path, hello=HELLO.replace("echo hello", "echo hi"))
    await install_texts(tmp_path, hello=newest)
    await start_runs(druks_db, first, {"run_id": "failed", "state": "failed"})
    await make_old(druks_db, "failed")
    await druks_db.commit()
    await reap_releases._function()
    api = header_app(tmp_path)
    api.dependency_overrides[current_account] = admin_account

    async with asgi_client(api) as client:
        shown = await client.get("/api/runs/failed")
        refused = await client.post("/api/runs/failed/retry")

    assert shown.status_code == 200
    assert refused.status_code == 409
    assert refused.json()["code"] == "FILES_REMOVED"


def test_doctor_runs_its_checks_when_postgres_does_not_answer(manifests, monkeypatch):
    def refuse():
        raise OperationalError("SELECT 1", {}, ConnectionError("refused"))

    monkeypatch.setattr(FileSet, "read_start", read_start)
    monkeypatch.setattr(FileSet, "read_current", refuse)
    monkeypatch.setattr(FileSet, "given", None)
    monkeypatch.setattr(doctor, "load_settings", get_settings)
    monkeypatch.setattr(doctor, "run_checks", run_checks := AsyncMock())
    monkeypatch.setattr(doctor, "print_results", lambda results: 0)

    assert doctor.main() == 0
    run_checks.assert_awaited_once_with(get_settings(), sandbox=False)


def test_doctor_names_postgres_when_druks_toml_configures_an_app_of_a_file(
    manifests, monkeypatch, capsys
):
    def refuse():
        raise OperationalError("SELECT 1", {}, ConnectionError("no answer"))

    monkeypatch.setattr(FileSet, "read_start", read_start)
    monkeypatch.setattr(FileSet, "read_current", refuse)
    monkeypatch.setattr(FileSet, "given", None)
    monkeypatch.setattr(doctor, "load_settings", get_settings)
    monkeypatch.setitem(get_settings().apps, "track_vendors", {})

    assert doctor.main() == 1
    printed = capsys.readouterr().out
    assert "no answer" in printed
    assert "track_vendors" not in printed
