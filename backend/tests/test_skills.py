import asyncio
import io
import tarfile
from datetime import UTC, datetime
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from conftest import IDENTITY_HEADER, header_app
from druks.accounts.enums import Role
from druks.accounts.models import Account
from druks.db import db_session
from druks.durable.constants import TASK_QUEUE
from druks.locks import lock
from druks.notifications.models import Notification
from druks.registry import service_registry
from druks.services.github.exceptions import GitHubAppNotInstalledError
from druks.settings import get_settings
from druks.signals import publish
from druks.skills import constants as skills
from druks.skills import install as install_mod
from druks.skills import routes as routes_mod
from druks.skills import subscribers, tasks
from druks.skills.datastructures import CollectionContents, InstalledSkill
from druks.skills.models import Skill, SkillCollection
from druks.testing import asgi_client, configure_app_for_test, make_settings
from fastapi.testclient import TestClient
from githubkit.exception import RequestError, RequestFailed
from githubkit.response import Response
from sqlalchemy import select


def _tarball(root: str, files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for relative, content in files.items():
            info = tarfile.TarInfo(f"{root}/{relative}")
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
    return buffer.getvalue()


def _patch_download(monkeypatch, archive: bytes) -> None:
    async def fake_download(repo):
        return archive

    monkeypatch.setattr(install_mod, "download_public_tarball", fake_download)


def _patch_github_client(monkeypatch, download_tarball) -> None:
    async def fake_client(repo):
        return SimpleNamespace(download_tarball=download_tarball)

    monkeypatch.setattr(install_mod.Github, "get_client", fake_client)


def _skill_md(name: str, description: str = "") -> bytes:
    description = description or f"the {name} skill"
    return f"---\nname: {name}\ndescription: {description}\n---\n# {name}\nbody\n".encode()


async def _fetch(url: str, skills_dir: Path, reserved: set[str] | None = None):
    return await install_mod.fetch_collection(url, skills_dir, reserved or set())


def _install_collection(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    files: dict[str, bytes],
) -> str:
    _patch_download(monkeypatch, _tarball("owner-repo-abc", files))
    response = client.post("/api/apps/skills", json={"url": "https://github.com/owner/repo"})
    assert response.status_code == 200
    return response.json()["id"]


async def test_fetch_collection_lands_every_skill(tmp_path, monkeypatch):
    _patch_download(
        monkeypatch,
        _tarball(
            "owner-repo-abc",
            {
                "alpha/SKILL.md": _skill_md("alpha"),
                "alpha/ref/r.md": b"ref",
                "nested/beta/SKILL.md": _skill_md("beta"),
            },
        ),
    )
    contents = await _fetch("https://github.com/owner/repo", tmp_path)

    assert contents.name == "owner/repo"
    assert sorted(skill.name for skill in contents.skills) == ["alpha", "beta"]
    assert (tmp_path / "alpha" / "SKILL.md").read_bytes() == _skill_md("alpha")
    assert (tmp_path / "alpha" / "ref" / "r.md").read_bytes() == b"ref"
    assert (tmp_path / "beta" / "SKILL.md").read_bytes() == _skill_md("beta")


async def test_fetch_collection_root_skill_is_a_collection_of_one(tmp_path, monkeypatch):
    _patch_download(monkeypatch, _tarball("owner-repo-abc", {"SKILL.md": _skill_md("solo")}))
    contents = await _fetch("https://github.com/owner/repo", tmp_path)

    assert [skill.name for skill in contents.skills] == ["solo"]
    assert (tmp_path / "solo" / "SKILL.md").read_bytes() == _skill_md("solo")


async def test_fetch_collection_downloads_through_the_github_app(tmp_path, monkeypatch):
    async def download_tarball(repo):
        return _tarball("owner-repo-abc", {"SKILL.md": _skill_md("private")})

    _patch_github_client(monkeypatch, download_tarball)
    _patch_download(monkeypatch, _tarball("owner-repo-abc", {"SKILL.md": _skill_md("public")}))
    contents = await _fetch("https://github.com/owner/repo", tmp_path)

    assert [skill.name for skill in contents.skills] == ["private"]


async def test_fetch_collection_is_anonymous_when_the_app_is_not_on_the_repo(tmp_path, monkeypatch):
    async def download_tarball(repo):
        raise GitHubAppNotInstalledError(repo, app="example-app")

    _patch_github_client(monkeypatch, download_tarball)
    _patch_download(monkeypatch, _tarball("owner-repo-abc", {"SKILL.md": _skill_md("public")}))
    contents = await _fetch("https://github.com/owner/repo", tmp_path)

    assert [skill.name for skill in contents.skills] == ["public"]


async def test_fetch_collection_names_the_private_repo_cause(tmp_path, monkeypatch):
    async def download_tarball(repo):
        raise GitHubAppNotInstalledError(repo, app="example-app")

    async def fake_download(repo):
        request = httpx.Request("GET", "https://api.github.com/repos/owner/repo/tarball")
        raise RequestFailed(Response(httpx.Response(404, request=request), Any))

    _patch_github_client(monkeypatch, download_tarball)
    monkeypatch.setattr(install_mod, "download_public_tarball", fake_download)
    with pytest.raises(ValueError, match="GitHub App"):
        await _fetch("https://github.com/owner/repo", tmp_path)


async def test_fetch_collection_rejects_missing_skill_md(tmp_path, monkeypatch):
    _patch_download(monkeypatch, _tarball("owner-repo-abc", {"README.md": b"no skill"}))
    with pytest.raises(ValueError, match="SKILL.md"):
        await _fetch("https://github.com/owner/repo", tmp_path)


async def test_fetch_collection_rejects_reserved_name(tmp_path, monkeypatch):
    _patch_download(monkeypatch, _tarball("owner-repo-abc", {"alpha/SKILL.md": _skill_md("alpha")}))
    with pytest.raises(ValueError, match="already installed"):
        await _fetch("https://github.com/owner/repo", tmp_path, reserved={"alpha"})


async def test_fetch_collection_rejects_path_traversal(tmp_path, monkeypatch):
    _patch_download(
        monkeypatch,
        _tarball("root", {"alpha/SKILL.md": _skill_md("alpha"), "alpha/../escape.txt": b"evil"}),
    )
    with pytest.raises(ValueError, match="Unsafe path"):
        await _fetch("https://github.com/owner/repo", tmp_path)


@pytest.mark.parametrize(
    ("url", "source"),
    [
        ("github.com/owner/repo", ("github.com", "owner/repo")),
        ("https://www.github.com/owner/repo.git", ("github.com", "owner/repo")),
        ("https://github.com/owner/repo/tree/main/skills", ("github.com", "owner/repo")),
        ("https://gitlab.com/acme/tools/skills", ("gitlab.com", "acme/tools/skills")),
        ("https://gitlab.com/acme/skills/-/tree/main", ("gitlab.com", "acme/skills")),
        ("https://www.gitlab.com/acme/skills", ("gitlab.com", "acme/skills")),
        ("https://Git.Example.com/acme/skills/src/branch/main", ("git.example.com", "acme/skills")),
        ("https://www.example.com/acme/skills", ("www.example.com", "acme/skills")),
    ],
)
def test_a_source_is_the_host_and_the_path_of_its_repository(url, source):
    assert install_mod.parse_source(url) == source


def test_a_source_with_no_repository_is_refused():
    with pytest.raises(ValueError, match="Not a repository URL"):
        install_mod.parse_source("https://github.com/owner")


async def test_collection_create_get_cascade_delete(druks_db):
    collection = await SkillCollection.create(
        druks_db,
        source="https://github.com/o/r",
        name="o/r",
        skills=[
            InstalledSkill(name="alpha", description="one", path="/p/alpha", content_hash="a"),
            InstalledSkill(name="beta", description="two", path="/p/beta", content_hash="b"),
        ],
    )
    assert (
        await SkillCollection.get_for_source(db_session(), "https://github.com/o/r")
    ).id == collection.id
    assert await Skill.installed_names(db_session()) == {"alpha", "beta"}
    assert [collection.name for collection in await SkillCollection.list_all(db_session())] == [
        "o/r"
    ]

    assert [skill.name for skill in await Skill.list_delivered(db_session(), ())] == [
        "alpha",
        "beta",
    ]
    assert [skill.name for skill in await Skill.list_delivered(db_session(), ("alpha",))] == [
        "alpha"
    ]

    (await Skill.get(db_session(), "alpha")).enabled = False
    await druks_db.flush()

    assert [skill.name for skill in await Skill.list_delivered(db_session(), ())] == ["beta"]
    assert await Skill.list_delivered(db_session(), ("alpha",)) == []

    await collection.delete()
    assert await SkillCollection.list_all(db_session()) == []
    assert await Skill.installed_names(db_session()) == set()


def test_collection_routes_install_list_remove(tmp_path, monkeypatch):
    async def fake_fetch(url, skills_dir, reserved_names):
        return CollectionContents(
            name="o/r",
            skills=[
                InstalledSkill(
                    name="alpha",
                    description="one",
                    path=str(Path(skills_dir) / "alpha"),
                    content_hash="a",
                )
            ],
        )

    monkeypatch.setattr(install_mod, "fetch_collection", fake_fetch)
    with TestClient(configure_app_for_test(settings=make_settings(tmp_path))) as client:
        created = client.post("/api/apps/skills", json={"url": "https://github.com/o/r"})
        assert created.status_code == 200
        body = created.json()
        assert body["name"] == "o/r"
        skill = body["skills"][0]
        assert skill["name"] == "alpha"
        assert skill["description"] == "one"
        assert skill["enabled"] is True
        assert "updatedAt" in skill
        collection_id = body["id"]

        toggled = client.patch(
            f"/api/apps/skills/{collection_id}/skills/alpha", json={"enabled": False}
        )
        assert toggled.status_code == 200
        assert toggled.json()["enabled"] is False
        listed_skill = client.get("/api/apps/skills").json()[0]["skills"][0]
        assert listed_skill["enabled"] is False

        assert (
            client.post("/api/apps/skills", json={"url": "https://github.com/o/r"}).status_code
            == 409
        )

        assert [collection["name"] for collection in client.get("/api/apps/skills").json()] == [
            "o/r"
        ]

        assert client.delete(f"/api/apps/skills/{collection_id}").status_code == 204
        assert client.get("/api/apps/skills").json() == []


async def test_sync_updates_changed_skill_and_timestamps(tmp_path, monkeypatch, druks_db):
    settings = make_settings(tmp_path)
    original_skill = _skill_md("alpha")
    updated_skill = _skill_md("alpha", "updated description")
    old_timestamp = datetime(2020, 1, 1, tzinfo=UTC)

    with TestClient(configure_app_for_test(settings=settings)) as client:
        collection_id = _install_collection(
            client,
            monkeypatch,
            {"alpha/SKILL.md": original_skill},
        )
        collection = await db_session().get(SkillCollection, collection_id)
        skill = await Skill.get(db_session(), "alpha")
        original_hash = skill.content_hash
        collection.updated_at = old_timestamp
        skill.updated_at = old_timestamp
        await db_session().flush()

        _patch_download(
            monkeypatch,
            _tarball("owner-repo-abc", {"alpha/SKILL.md": updated_skill}),
        )
        response = client.post(f"/api/apps/skills/{collection_id}/sync")
        assert response.status_code == 200
        assert response.json()["skills"][0]["description"] == "updated description"

        await db_session().refresh(skill)
        await db_session().refresh(collection)
        assert skill.description == "updated description"
        assert skill.content_hash != original_hash
        assert skill.updated_at > old_timestamp
        assert collection.updated_at > old_timestamp
        assert (settings.skills_dir / "alpha" / "SKILL.md").read_bytes() == updated_skill

        skill_timestamp = skill.updated_at
        collection.updated_at = old_timestamp
        await db_session().flush()
        response = client.post(f"/api/apps/skills/{collection_id}/sync")
        assert response.status_code == 200

        await db_session().refresh(skill)
        await db_session().refresh(collection)
        assert skill.updated_at == skill_timestamp
        assert collection.updated_at > old_timestamp


async def test_sync_adds_new_skill(tmp_path, monkeypatch, druks_db):
    settings = make_settings(tmp_path)
    alpha_skill = _skill_md("alpha")
    beta_skill = _skill_md("beta")

    with TestClient(configure_app_for_test(settings=settings)) as client:
        collection_id = _install_collection(
            client,
            monkeypatch,
            {"alpha/SKILL.md": alpha_skill},
        )
        _patch_download(
            monkeypatch,
            _tarball(
                "owner-repo-abc",
                {
                    "alpha/SKILL.md": alpha_skill,
                    "beta/SKILL.md": beta_skill,
                },
            ),
        )

        response = client.post(f"/api/apps/skills/{collection_id}/sync")
        assert response.status_code == 200
        assert [skill["name"] for skill in response.json()["skills"]] == ["alpha", "beta"]

        druks_db.expunge_all()
        assert (await Skill.get(db_session(), "beta")).collection_id == collection_id
        assert (settings.skills_dir / "beta" / "SKILL.md").read_bytes() == beta_skill


async def test_sync_removes_missing_skill_and_files(tmp_path, monkeypatch, druks_db):
    settings = make_settings(tmp_path)
    alpha_skill = _skill_md("alpha")
    beta_skill = _skill_md("beta")

    with TestClient(configure_app_for_test(settings=settings)) as client:
        collection_id = _install_collection(
            client,
            monkeypatch,
            {
                "alpha/SKILL.md": alpha_skill,
                "beta/SKILL.md": beta_skill,
            },
        )
        beta_path = settings.skills_dir / "beta"
        assert beta_path.is_dir()
        _patch_download(
            monkeypatch,
            _tarball("owner-repo-abc", {"alpha/SKILL.md": alpha_skill}),
        )

        response = client.post(f"/api/apps/skills/{collection_id}/sync")
        assert response.status_code == 200
        assert [skill["name"] for skill in response.json()["skills"]] == ["alpha"]

        druks_db.expunge_all()
        assert not await Skill.get(db_session(), "beta")
        assert not beta_path.exists()


async def test_sync_preserves_disabled_skill(tmp_path, monkeypatch, druks_db):
    alpha_skill = _skill_md("alpha")

    with TestClient(configure_app_for_test(settings=make_settings(tmp_path))) as client:
        collection_id = _install_collection(
            client,
            monkeypatch,
            {"alpha/SKILL.md": alpha_skill},
        )
        skill = await Skill.get(db_session(), "alpha")
        skill.enabled = False
        await db_session().flush()
        _patch_download(
            monkeypatch,
            _tarball("owner-repo-abc", {"alpha/SKILL.md": alpha_skill}),
        )

        response = client.post(f"/api/apps/skills/{collection_id}/sync")
        assert response.status_code == 200
        assert response.json()["skills"][0]["enabled"] is False

        await db_session().refresh(skill)
        assert skill.enabled is False


def test_sync_nonexistent_collection_returns_404(tmp_path):
    with TestClient(configure_app_for_test(settings=make_settings(tmp_path))) as client:
        response = client.post("/api/apps/skills/unknown/sync")

    assert response.status_code == 404
    assert response.json()["detail"] == "Collection 'unknown' not found"


def test_sync_allows_collection_own_existing_skill_name(tmp_path, monkeypatch):
    alpha_skill = _skill_md("alpha")

    with TestClient(configure_app_for_test(settings=make_settings(tmp_path))) as client:
        collection_id = _install_collection(
            client,
            monkeypatch,
            {"alpha/SKILL.md": alpha_skill},
        )
        _patch_download(
            monkeypatch,
            _tarball("owner-repo-abc", {"alpha/SKILL.md": alpha_skill}),
        )

        response = client.post(f"/api/apps/skills/{collection_id}/sync")

    assert response.status_code == 200
    assert [skill["name"] for skill in response.json()["skills"]] == ["alpha"]


def _upload(client: TestClient, files: dict[str, bytes], path: str = "/api/apps/skills/upload"):
    return client.post(path, files=[("files", (name, content)) for name, content in files.items()])


async def test_upload_saves_each_skill_folder(tmp_path, druks_db):
    settings = make_settings(tmp_path)
    with TestClient(configure_app_for_test(settings=settings)) as client:
        response = _upload(
            client,
            {
                "my-skills/pdf/SKILL.md": _skill_md("pdf"),
                "my-skills/pdf/scripts/run.sh": b"echo pdf",
                "my-skills/notes/SKILL.md": _skill_md("notes"),
            },
        )

    assert response.status_code == 200
    body = response.json()
    assert (body["name"], body["source"], body["isUpload"]) == (
        "my-skills",
        "upload:my-skills",
        True,
    )
    assert sorted(skill["name"] for skill in body["skills"]) == ["notes", "pdf"]
    assert (settings.skills_dir / "pdf" / "scripts" / "run.sh").read_bytes() == b"echo pdf"
    assert await Skill.installed_names(db_session()) == {"notes", "pdf"}


def test_upload_of_a_folder_that_is_one_skill(tmp_path):
    with TestClient(configure_app_for_test(settings=make_settings(tmp_path))) as client:
        response = _upload(client, {"pdf/SKILL.md": b"# no frontmatter"})

    assert response.status_code == 200
    assert [skill["name"] for skill in response.json()["skills"]] == ["pdf"]


@pytest.mark.parametrize(
    "path",
    ["my-skills/../escape.txt", "/my-skills/escape.txt", "my-skills\\escape.txt", "my-skills/./x"],
)
def test_upload_refuses_an_unsafe_path_before_any_write(tmp_path, path):
    settings = make_settings(tmp_path)
    with TestClient(configure_app_for_test(settings=settings)) as client:
        response = _upload(client, {"my-skills/alpha/SKILL.md": _skill_md("alpha"), path: b"x"})

    assert response.status_code == 422
    assert response.json()["detail"] == f"Unsafe path: {path}"
    assert not (settings.skills_dir / "alpha").exists()


async def test_github_import_refuses_an_unsafe_path_before_any_write(tmp_path, monkeypatch):
    _patch_download(
        monkeypatch,
        _tarball(
            "root",
            {
                "alpha/SKILL.md": _skill_md("alpha"),
                "beta/SKILL.md": _skill_md("beta"),
                "beta/../escape.txt": b"x",
            },
        ),
    )
    with pytest.raises(ValueError, match="Unsafe path"):
        await _fetch("https://github.com/owner/repo", tmp_path)
    assert not (tmp_path / "alpha").exists()


def test_upload_refuses_two_top_folders(tmp_path):
    with TestClient(configure_app_for_test(settings=make_settings(tmp_path))) as client:
        response = _upload(
            client, {"one/alpha/SKILL.md": _skill_md("alpha"), "two/beta/SKILL.md": _skill_md("b")}
        )

    assert response.status_code == 422
    assert response.json()["detail"] == "Upload one folder."


def test_upload_refuses_a_folder_larger_than_the_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(routes_mod, "MAX_UPLOAD_BYTES", 10)
    with TestClient(configure_app_for_test(settings=make_settings(tmp_path))) as client:
        response = _upload(client, {"my-skills/alpha/SKILL.md": _skill_md("alpha")})

    assert response.status_code == 413
    assert response.json()["detail"].startswith("That folder is larger than")


def test_upload_refuses_a_used_folder_and_a_used_skill_name(tmp_path, monkeypatch):
    with TestClient(configure_app_for_test(settings=make_settings(tmp_path))) as client:
        _install_collection(client, monkeypatch, {"alpha/SKILL.md": _skill_md("alpha")})
        assert _upload(client, {"my-skills/beta/SKILL.md": _skill_md("beta")}).status_code == 200

        again = _upload(client, {"my-skills/gamma/SKILL.md": _skill_md("gamma")})
        clash = _upload(client, {"other/alpha/SKILL.md": _skill_md("alpha")})

    assert again.status_code == 409
    assert again.json()["detail"] == (
        "A folder named my-skills is already uploaded. Remove it first, "
        "or press Upload again on its card."
    )
    assert clash.status_code == 422
    assert clash.json()["detail"] == "Skill names already installed: alpha"


def test_upload_of_a_folder_with_no_skill(tmp_path):
    with TestClient(configure_app_for_test(settings=make_settings(tmp_path))) as client:
        response = _upload(client, {"my-skills/README.md": b"no skill"})

    assert response.status_code == 422
    assert response.json()["detail"] == "No SKILL.md found. Each skill is a folder with a SKILL.md."


async def test_upload_again_replaces_the_skills(tmp_path, druks_db):
    settings = make_settings(tmp_path)
    with TestClient(configure_app_for_test(settings=settings)) as client:
        created = _upload(
            client,
            {
                "my-skills/alpha/SKILL.md": _skill_md("alpha"),
                "my-skills/beta/SKILL.md": _skill_md("beta"),
            },
        ).json()
        response = _upload(
            client,
            {
                "renamed/alpha/SKILL.md": _skill_md("alpha", "changed"),
                "renamed/gamma/SKILL.md": _skill_md("gamma"),
            },
            path=f"/api/apps/skills/{created['id']}/upload",
        )

    assert response.status_code == 200
    body = response.json()
    assert (body["name"], body["source"]) == ("my-skills", "upload:my-skills")
    assert [(skill["name"], skill["description"]) for skill in body["skills"]] == [
        ("alpha", "changed"),
        ("gamma", "the gamma skill"),
    ]
    assert not (settings.skills_dir / "beta").exists()
    assert b"changed" in (settings.skills_dir / "alpha" / "SKILL.md").read_bytes()
    druks_db.expunge_all()
    assert await Skill.installed_names(db_session()) == {"alpha", "gamma"}


def test_sync_and_upload_again_name_the_other_button(tmp_path, monkeypatch):
    with TestClient(configure_app_for_test(settings=make_settings(tmp_path))) as client:
        github_id = _install_collection(client, monkeypatch, {"alpha/SKILL.md": _skill_md("alpha")})
        upload_id = _upload(client, {"my-skills/beta/SKILL.md": _skill_md("beta")}).json()["id"]

        sync = client.post(f"/api/apps/skills/{upload_id}/sync")
        upload = _upload(
            client,
            {"x/alpha/SKILL.md": _skill_md("alpha")},
            path=f"/api/apps/skills/{github_id}/upload",
        )
        listed = {
            collection["id"]: collection["isUpload"]
            for collection in client.get("/api/apps/skills").json()
        }

    assert (sync.status_code, sync.json()["detail"]) == (
        422,
        "This collection comes from a folder. Press Upload again.",
    )
    assert (upload.status_code, upload.json()["detail"]) == (
        422,
        "This collection comes from a repository. Press Sync now.",
    )
    assert listed == {github_id: False, upload_id: True}


async def test_github_import_reads_only_the_skill_folders(tmp_path, monkeypatch):
    _patch_download(
        monkeypatch,
        _tarball("root", {"alpha/SKILL.md": _skill_md("alpha"), "docs/a\\b.txt": b"x"}),
    )
    contents = await _fetch("https://github.com/owner/repo", tmp_path)
    assert [skill.name for skill in contents.skills] == ["alpha"]


@pytest.fixture
def gitlab(declared_services, monkeypatch):
    # No app of the suite uses GitLab, so only the tests that need it declare it.
    module = import_module("druks.services.gitlab")
    service_registry.register(module.Gitlab)
    card = SimpleNamespace(identity={}, secrets={"api_key": "glpat-secret-gitlab-token"})
    monkeypatch.setattr(module.Gitlab, "get", AsyncMock(return_value=card))
    return module


def _service_answers(monkeypatch, *answers: httpx.Response) -> list[httpx.Request]:
    """The service: each request takes the next of ``answers``. Returns the requests."""
    requests: list[httpx.Request] = []
    queued = list(answers)

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return queued.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return requests


async def test_a_gitlab_collection_reads_the_default_branch_with_the_token(
    tmp_path, monkeypatch, gitlab
):
    archive = _tarball("skills-main-abc", {"alpha/SKILL.md": _skill_md("alpha")})
    requests = _service_answers(monkeypatch, httpx.Response(200, content=archive))

    contents = await _fetch("https://gitlab.com/acme/tools/skills", tmp_path)

    assert contents.name == "acme/tools/skills"
    assert [skill.name for skill in contents.skills] == ["alpha"]
    [request] = requests
    assert str(request.url) == (
        "https://gitlab.com/api/v4/projects/acme%2Ftools%2Fskills/repository/archive.tar.gz"
    )
    assert request.headers["authorization"] == "Bearer glpat-secret-gitlab-token"


async def test_a_refusal_of_gitlab_refuses_the_collection(tmp_path, monkeypatch, gitlab):
    _service_answers(monkeypatch, httpx.Response(404, json={"message": "404 Project Not Found"}))

    with pytest.raises(ValueError, match="404 Project Not Found"):
        await _fetch("https://gitlab.com/acme/skills", tmp_path)


async def test_a_gitlab_collection_needs_gitlab_on(tmp_path, declared_services):
    service_registry._items.pop("gitlab", None)

    with pytest.raises(ValueError, match=r"Turn it on with \[services.gitlab\]"):
        await _fetch("https://gitlab.com/acme/skills", tmp_path)


@pytest.fixture
def forgejo(declared_services, monkeypatch):
    # No app of the suite uses Forgejo, so only the tests that need it declare it.
    module = import_module("druks.services.forgejo")
    service_registry.register(module.Forgejo)
    card = SimpleNamespace(identity={"host": "git.example.com"}, secrets={"api_key": "fj-token"})
    monkeypatch.setattr(module.Forgejo, "get", AsyncMock(return_value=card))
    return module


async def test_a_forgejo_collection_reads_the_default_branch_with_the_token(
    tmp_path, monkeypatch, forgejo
):
    archive = _tarball("skills", {"alpha/SKILL.md": _skill_md("alpha")})
    requests = _service_answers(
        monkeypatch,
        httpx.Response(200, json={"full_name": "acme/skills", "default_branch": "trunk"}),
        httpx.Response(200, content=archive),
    )

    contents = await _fetch("https://git.example.com/acme/skills", tmp_path)

    assert contents.name == "acme/skills"
    assert [skill.name for skill in contents.skills] == ["alpha"]
    assert [str(request.url) for request in requests] == [
        "https://git.example.com/api/v1/repos/acme/skills",
        "https://git.example.com/api/v1/repos/acme/skills/archive/trunk.tar.gz",
    ]
    assert {request.headers["authorization"] for request in requests} == {"token fj-token"}


async def test_a_refusal_of_forgejo_refuses_the_collection(tmp_path, monkeypatch, forgejo):
    _service_answers(
        monkeypatch, httpx.Response(404, json={"message": "The target couldn't be found."})
    )

    with pytest.raises(ValueError, match="The target couldn't be found."):
        await _fetch("https://git.example.com/acme/skills", tmp_path)


async def test_a_collection_on_another_host_than_forgejo_is_refused(tmp_path, forgejo):
    with pytest.raises(
        ValueError, match="Not a repository on github.com, gitlab.com or git.example.com"
    ):
        await _fetch("https://codeberg.org/acme/skills", tmp_path)


async def test_a_collection_on_another_host_needs_forgejo_on(tmp_path, declared_services):
    service_registry._items.pop("forgejo", None)

    with pytest.raises(
        ValueError,
        match=r"Not a repository on github.com or gitlab.com: .* Turn it on with "
        r"\[services.forgejo\]",
    ):
        await _fetch("https://git.example.com/acme/skills", tmp_path)


async def _add_collection(monkeypatch, skills_dir: Path) -> SkillCollection:
    """The collection of github.com/owner/repo, with the skill alpha."""
    source = "https://github.com/owner/repo"
    _patch_download(monkeypatch, _tarball("root", {"alpha/SKILL.md": _skill_md("alpha")}))
    contents = await _fetch(source, skills_dir)
    return await SkillCollection.create(
        db_session(), source=source, name=contents.name, skills=contents.skills
    )


# alpha, and beta, which is new to the collection.
TWO_SKILLS = {"alpha/SKILL.md": _skill_md("alpha"), "beta/SKILL.md": _skill_md("beta")}


def _patch_debouncer(monkeypatch) -> MagicMock:
    debouncer = MagicMock()
    debouncer.return_value.debounce_async = AsyncMock()
    monkeypatch.setattr(subscribers, "DebouncerClient", debouncer)
    return debouncer


@pytest.mark.parametrize(
    ("source", "event", "facts"),
    [
        (
            "https://github.com/Owner/Repo",
            "github.repo_pushed",
            {"repo": "owner/repo", "paths": []},
        ),
        (
            "https://gitlab.com/acme/tools/skills",
            "gitlab.repo_pushed",
            {"project_id": 42, "project_path": "acme/tools/skills"},
        ),
        (
            "https://git.example.com/acme/skills",
            "forgejo.repo_pushed",
            {"repo": "acme/skills"},
        ),
    ],
    ids=["github", "gitlab", "forgejo"],
)
async def test_a_push_to_the_default_branch_waits_for_the_pushes_after_it(
    druks_db, tmp_path, monkeypatch, forgejo, source, event, facts
):
    collection = await _add_collection(monkeypatch, tmp_path)
    collection.source = source
    await druks_db.flush()
    debouncer = _patch_debouncer(monkeypatch)

    await publish(event, **facts, to_default_branch=False)
    assert debouncer.call_count == 0
    await publish(event, **facts, to_default_branch=True)

    [(_client, options), timeout] = [debouncer.call_args.args, debouncer.call_args.kwargs]
    assert options == {"workflow_name": "skills.sync_skill_collection", "queue_name": TASK_QUEUE}
    assert timeout == {"debounce_timeout_sec": skills.SYNC_DELAY_LIMIT_SECONDS}
    debouncer.return_value.debounce_async.assert_awaited_once_with(
        collection.id, skills.SYNC_DELAY_SECONDS, {"collection_id": collection.id}
    )


async def test_a_push_to_the_same_path_on_another_host_queues_nothing(
    druks_db, tmp_path, monkeypatch
):
    await _add_collection(monkeypatch, tmp_path)
    debouncer = _patch_debouncer(monkeypatch)

    await publish(
        "gitlab.repo_pushed", project_id=42, project_path="owner/repo", to_default_branch=True
    )

    assert debouncer.call_count == 0


async def test_a_sync_after_a_push_takes_the_new_skills(druks_db, monkeypatch, tmp_data_dir):
    skills_dir = get_settings().skills_dir
    collection = await _add_collection(monkeypatch, skills_dir)
    _patch_download(
        monkeypatch,
        _tarball("root", TWO_SKILLS),
    )

    await tasks.sync_skill_collection._function(collection_id=collection.id)

    assert [skill.name for skill in collection.skills] == ["alpha", "beta"]
    assert (skills_dir / "beta" / "SKILL.md").exists()


def _refused_with_a_clash(monkeypatch) -> None:
    _patch_download(
        monkeypatch,
        _tarball("root", TWO_SKILLS),
    )


def _refused_by_github(monkeypatch) -> None:
    async def fake_download(repo):
        request = httpx.Request("GET", "https://api.github.com/repos/owner/repo/tarball")
        raise RequestFailed(Response(httpx.Response(502, request=request), Any))

    monkeypatch.setattr(install_mod, "download_public_tarball", fake_download)


def _github_out_of_reach(monkeypatch) -> None:
    async def fake_download(repo):
        raise RequestError(httpx.ConnectError("Name or service not known"))

    monkeypatch.setattr(install_mod, "download_public_tarball", fake_download)


@pytest.mark.parametrize(
    ("refuse", "reason"),
    [
        (_refused_with_a_clash, "Skill names already installed: beta"),
        (_refused_by_github, "502"),
        (_github_out_of_reach, "Name or service not known"),
    ],
    ids=["clash", "download", "network"],
)
async def test_a_refused_sync_keeps_the_skills_and_tells_each_admin_once(
    druks_db, monkeypatch, tmp_data_dir, refuse, reason
):
    skills_dir = get_settings().skills_dir
    collection = await _add_collection(monkeypatch, skills_dir)
    await SkillCollection.create(
        druks_db,
        source="upload:other",
        name="other",
        skills=[InstalledSkill(name="beta", description="", path="/p/beta", content_hash="b")],
    )
    accounts = []
    for email, role in [
        ("ana@example.com", Role.ADMIN),
        ("bo@example.com", Role.ADMIN),
        ("cy@example.com", Role.MEMBER),
    ]:
        account = await Account.get_or_create(druks_db, email)
        account.role = role
        accounts.append(account)
    await druks_db.flush()
    refuse(monkeypatch)

    await tasks.sync_skill_collection._function(collection_id=collection.id)
    await tasks.sync_skill_collection._function(collection_id=collection.id)

    assert [skill.name for skill in collection.skills] == ["alpha"]
    received = [
        list(
            await druks_db.scalars(
                select(Notification).where(
                    Notification.account_id == account.id,
                    Notification.reason == skills.SYNC_FAILED_REASON,
                )
            )
        )
        for account in accounts
    ]
    assert [len(notifications) for notifications in received] == [1, 1, 0]
    body = received[0][0].body
    assert body.startswith(
        "A push to owner/repo did not update its skills, so they stay as they were. "
    )
    assert reason in body


async def test_a_failed_push_stays_in_each_admins_updates_until_a_successful_sync(
    druks_db, monkeypatch, tmp_data_dir, tmp_path
):
    collection = await _add_collection(monkeypatch, get_settings().skills_dir)
    first = await Account.get_or_create(druks_db, "first@example.com")
    second = await Account.get_or_create(druks_db, "second@example.com")
    second.role = Role.ADMIN
    await druks_db.flush()
    _refused_by_github(monkeypatch)
    await tasks.sync_skill_collection._function(collection_id=collection.id)
    _github_out_of_reach(monkeypatch)
    await tasks.sync_skill_collection._function(collection_id=collection.id)

    async with asgi_client(header_app(tmp_path)) as client:
        for account in (first, second):
            headers = {IDENTITY_HEADER: account.username}
            [item] = (await client.get("/api/inbox/updates", headers=headers)).json()
            assert item["collection"] == collection.id
            assert "Name or service not known" in item["syncFailure"]
        member = {IDENTITY_HEADER: "member@example.com"}
        assert (await client.get("/api/inbox/updates", headers=member)).json() == []
        _patch_download(monkeypatch, _tarball("root", TWO_SKILLS))
        await tasks.sync_skill_collection._function(collection_id=collection.id)
        headers = {IDENTITY_HEADER: first.username}
        assert (await client.get("/api/inbox/updates", headers=headers)).json() == []
        _refused_by_github(monkeypatch)
        await tasks.sync_skill_collection._function(collection_id=collection.id)
        [item] = (await client.get("/api/inbox/updates", headers=headers)).json()
        assert "502" in item["syncFailure"]


async def test_a_sync_that_waits_for_a_removal_finds_the_collection_deleted(
    druks_db, monkeypatch, tmp_data_dir
):
    skills_dir = get_settings().skills_dir
    collection = await _add_collection(monkeypatch, skills_dir)
    collection_id = collection.id

    async with lock(f"{skills.COLLECTION_LOCK_PREFIX}{collection_id}"):
        waiting = asyncio.create_task(SkillCollection.sync(druks_db, collection_id, skills_dir))
        await asyncio.sleep(0.5)
        assert not waiting.done()
        for skill in collection.skills:
            install_mod.remove_files(skill.path)
        await collection.delete()

    assert await waiting is None
    assert not (skills_dir / "alpha").exists()


async def test_a_removal_waits_for_a_sync_of_the_collection(
    druks_db, druks_client, monkeypatch, tmp_data_dir
):
    collection = await _add_collection(monkeypatch, get_settings().skills_dir)

    async with lock(f"{skills.COLLECTION_LOCK_PREFIX}{collection.id}"):
        removal = asyncio.create_task(druks_client.delete(f"/api/apps/skills/{collection.id}"))
        await asyncio.sleep(0.5)
        assert not removal.done()

    assert (await removal).status_code == 204


async def test_a_sync_now_that_waits_for_a_removal_answers_not_found(
    druks_db, druks_client, monkeypatch, tmp_data_dir
):
    skills_dir = get_settings().skills_dir
    collection = await _add_collection(monkeypatch, skills_dir)
    collection_id = collection.id

    async with lock(f"{skills.COLLECTION_LOCK_PREFIX}{collection_id}"):
        sync = asyncio.create_task(druks_client.post(f"/api/apps/skills/{collection_id}/sync"))
        await asyncio.sleep(0.5)
        assert not sync.done()
        for skill in collection.skills:
            install_mod.remove_files(skill.path)
        await collection.delete()

    assert (await sync).status_code == 404
    assert not (skills_dir / "alpha").exists()
