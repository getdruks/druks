import io
import tarfile
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from druks.db import db_session
from druks.services.github.exceptions import GitHubAppNotInstalledError
from druks.skills import install as install_mod
from druks.skills import routes as routes_mod
from druks.skills.datastructures import CollectionContents, InstalledSkill
from druks.skills.models import Skill, SkillCollection
from druks.testing import configure_app_for_test, make_settings
from fastapi.testclient import TestClient
from githubkit.exception import RequestFailed
from githubkit.response import Response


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
    response = client.post("/api/skills", json={"url": "https://github.com/owner/repo"})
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


def test_scheme_less_github_url_accepted():
    assert install_mod._parse_github_repo("github.com/owner/repo") == "owner/repo"


def test_non_github_url_rejected():
    with pytest.raises(ValueError, match="GitHub"):
        install_mod._parse_github_repo("https://gitlab.com/owner/repo")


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
        created = client.post("/api/skills", json={"url": "https://github.com/o/r"})
        assert created.status_code == 200
        body = created.json()
        assert body["name"] == "o/r"
        skill = body["skills"][0]
        assert skill["name"] == "alpha"
        assert skill["description"] == "one"
        assert skill["enabled"] is True
        assert "updatedAt" in skill
        collection_id = body["id"]

        toggled = client.patch(f"/api/skills/{collection_id}/skills/alpha", json={"enabled": False})
        assert toggled.status_code == 200
        assert toggled.json()["enabled"] is False
        listed_skill = client.get("/api/skills").json()[0]["skills"][0]
        assert listed_skill["enabled"] is False

        assert client.post("/api/skills", json={"url": "https://github.com/o/r"}).status_code == 409

        assert [collection["name"] for collection in client.get("/api/skills").json()] == ["o/r"]

        assert client.delete(f"/api/skills/{collection_id}").status_code == 204
        assert client.get("/api/skills").json() == []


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
        response = client.post(f"/api/skills/{collection_id}/sync")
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
        response = client.post(f"/api/skills/{collection_id}/sync")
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

        response = client.post(f"/api/skills/{collection_id}/sync")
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

        response = client.post(f"/api/skills/{collection_id}/sync")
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

        response = client.post(f"/api/skills/{collection_id}/sync")
        assert response.status_code == 200
        assert response.json()["skills"][0]["enabled"] is False

        await db_session().refresh(skill)
        assert skill.enabled is False


def test_sync_nonexistent_collection_returns_404(tmp_path):
    with TestClient(configure_app_for_test(settings=make_settings(tmp_path))) as client:
        response = client.post("/api/skills/unknown/sync")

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

        response = client.post(f"/api/skills/{collection_id}/sync")

    assert response.status_code == 200
    assert [skill["name"] for skill in response.json()["skills"]] == ["alpha"]


def _upload(client: TestClient, files: dict[str, bytes], path: str = "/api/skills/upload"):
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
            path=f"/api/skills/{created['id']}/upload",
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

        sync = client.post(f"/api/skills/{upload_id}/sync")
        upload = _upload(
            client, {"x/alpha/SKILL.md": _skill_md("alpha")}, path=f"/api/skills/{github_id}/upload"
        )
        listed = {
            collection["id"]: collection["isUpload"]
            for collection in client.get("/api/skills").json()
        }

    assert (sync.status_code, sync.json()["detail"]) == (
        422,
        "This collection comes from a folder. Press Upload again.",
    )
    assert (upload.status_code, upload.json()["detail"]) == (
        422,
        "This collection comes from GitHub. Press Sync now.",
    )
    assert listed == {github_id: False, upload_id: True}


async def test_github_import_reads_only_the_skill_folders(tmp_path, monkeypatch):
    _patch_download(
        monkeypatch,
        _tarball("root", {"alpha/SKILL.md": _skill_md("alpha"), "docs/a\\b.txt": b"x"}),
    )
    contents = await _fetch("https://github.com/owner/repo", tmp_path)
    assert [skill.name for skill in contents.skills] == ["alpha"]
