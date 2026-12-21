import hashlib
import io
import shutil
import tarfile
from pathlib import Path
from urllib.parse import urlparse

import httpx
from githubkit.exception import RequestError, RequestFailed

from druks.registry import service_registry
from druks.services.exceptions import ServiceNotConnectedError
from druks.services.github import Github
from druks.services.github.client import download_public_tarball
from druks.services.github.exceptions import GitHubAppNotInstalledError

from .datastructures import CollectionContents, InstalledSkill

# What a read of a collection refuses with: a check of its files, or the answer of its host.
FETCH_ERRORS = (ValueError, RequestError)


async def fetch_collection(
    url: str, skills_dir: Path, reserved_names: set[str]
) -> CollectionContents:
    """Fetch the tarball of a repository on GitHub, GitLab.com or Forgejo, place every
    ``SKILL.md`` it contains under ``skills_dir/<name>/``, and return the collection's
    contents. Each skill's ``SKILL.md`` frontmatter names it. ``reserved_names`` are skill
    names already installed (by other collections) — a clash rejects the whole install, since
    the flat skills dir and its VM projection share one global name namespace."""
    host, repo = parse_source(url)
    if host == "github.com":
        try:
            github = await Github.get_client(repo)
            archive = await github.download_tarball(repo)
        except (ServiceNotConnectedError, GitHubAppNotInstalledError):
            try:
                archive = await download_public_tarball(repo)
            except RequestFailed as error:
                if error.response.status_code != 404:
                    raise
                raise ValueError(
                    "Repository not found. A private repository needs the GitHub App installed "
                    "on it."
                ) from error
    else:
        slug = "gitlab" if host == "gitlab.com" else "forgejo"
        # Found by its slug: an import would load the service in an installation that left it
        # out.
        service = service_registry.get(slug)
        if not service:
            if slug == "gitlab":
                raise ValueError(
                    "gitlab.com needs the service gitlab. Turn it on with [services.gitlab] in "
                    "druks.toml."
                )
            raise ValueError(
                f"Not a repository on github.com or gitlab.com: {url!r}. A Forgejo host needs "
                "the service forgejo. Turn it on with [services.forgejo] in druks.toml."
            )
        try:
            client = await service.get_client()
        except ServiceNotConnectedError as error:
            raise ValueError(str(error)) from error
        # Forgejo serves the host on its card only.
        if (service_host := await service.get_host()) != host:
            raise ValueError(
                f"Not a repository on github.com, gitlab.com or {service_host}: {url!r}"
            )
        try:
            archive = await client.download_tarball(repo)
        except client.error as error:
            raise ValueError(str(error)) from error
        except httpx.TransportError as error:
            raise ValueError(f"{client.name} did not answer: {type(error).__name__}") from error
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        members = [member for member in tar.getmembers() if member.isfile()]
        # Read only the skill folders: the rest of a repository can be large.
        roots = tuple(
            member.name.removesuffix("SKILL.md")
            for member in members
            if member.name.endswith("/SKILL.md")
        )
        files = {
            member.name: extracted.read()
            for member in members
            if member.name.startswith(roots) and (extracted := tar.extractfile(member))
        }
    return CollectionContents(name=repo, skills=install_files(files, skills_dir, reserved_names))


def install_files(
    files: dict[str, bytes], skills_dir: Path, reserved_names: set[str]
) -> list[InstalledSkill]:
    """Place every ``SKILL.md`` folder of ``files`` under ``skills_dir/<name>/``. The keys
    are paths under one top folder: the root of a repository tarball, or the folder that an
    admin uploaded. Every path and name is checked before the first file is written."""
    discovered = _discover_skills(files)
    if not discovered:
        raise ValueError("No SKILL.md found. Each skill is a folder with a SKILL.md.")
    get_top_folder(files)
    _reject_name_clashes(discovered, reserved_names)
    installed: list[InstalledSkill] = []
    for name, description, skill_root in discovered:
        target = skills_dir / name
        _write_skill(files, skill_root, target)
        installed.append(
            InstalledSkill(
                name=name,
                description=description,
                path=str(target),
                content_hash=_hash_tree(target),
            )
        )
    return installed


def get_top_folder(files: dict[str, bytes]) -> str:
    """The one folder that holds every path. A path that could leave it is refused."""
    for path in files:
        segments = path.split("/")
        if "\\" in path or any(segment in ("", ".", "..") for segment in segments):
            raise ValueError(f"Unsafe path: {path}")
    folders = {path.split("/", 1)[0] for path in files}
    if len(folders) != 1:
        raise ValueError("Upload one folder.")
    return folders.pop()


def remove_files(path: str) -> None:
    skill_dir = Path(path)
    if skill_dir.is_dir():
        shutil.rmtree(skill_dir)


def parse_source(url: str) -> tuple[str, str]:
    """The host and the path of the repository of a collection's URL, such as
    ``("github.com", "owner/repo")``. A GitLab path keeps its subgroups. Any other host is a
    Forgejo host."""
    if "://" not in url:
        url = f"https://{url}"
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    if host in ("www.github.com", "www.gitlab.com"):
        host = host.removeprefix("www.")
    parts = [part for part in parsed.path.split("/") if part]
    if host == "gitlab.com":
        # A page of a project, such as its files, is under /-/ after the path.
        parts = parts[: parts.index("-")] if "-" in parts else parts
    else:
        parts = parts[:2]
    if len(parts) < 2:
        raise ValueError(f"Not a repository URL: {url!r}")
    return host, "/".join(parts).removesuffix(".git")


def _discover_skills(files: dict[str, bytes]) -> list[tuple[str, str, str]]:
    skills: list[tuple[str, str, str]] = []
    for path, content in files.items():
        if not path.endswith("/SKILL.md"):
            continue
        skill_root = path.removesuffix("/SKILL.md")
        frontmatter = _parse_frontmatter(content.decode("utf-8", "replace"))
        name = frontmatter.get("name") or skill_root.rsplit("/", 1)[-1]
        _validate_name(name)
        skills.append((name, frontmatter.get("description", ""), skill_root))
    return skills


def _reject_name_clashes(discovered: list[tuple[str, str, str]], reserved_names: set[str]) -> None:
    names = [name for name, _description, _root in discovered]
    duplicates = sorted({name for name in names if names.count(name) > 1})
    if duplicates:
        raise ValueError(f"The same skill name is used twice: {', '.join(duplicates)}")
    clashes = sorted(set(names) & reserved_names)
    if clashes:
        raise ValueError(f"Skill names already installed: {', '.join(clashes)}")


def _parse_frontmatter(text: str) -> dict[str, str]:
    lines = text.splitlines()
    fields: dict[str, str] = {}
    if lines and lines[0].strip() == "---":
        for line in lines[1:]:
            if line.strip() == "---":
                break
            key, separator, value = line.partition(":")
            if separator:
                fields[key.strip()] = value.strip().strip("'\"")
    return fields


def _validate_name(name: str) -> None:
    if not name or "/" in name or "\\" in name or name.startswith("."):
        raise ValueError(f"Unsafe skill name: {name!r}")


def _write_skill(files: dict[str, bytes], skill_root: str, target: Path) -> None:
    if target.exists():
        shutil.rmtree(target)
    prefix = f"{skill_root}/"
    safe_root = target.resolve()
    for path, content in files.items():
        if not path.startswith(prefix):
            continue
        destination = (target / path.removeprefix(prefix)).resolve()
        # A second guard: get_top_folder already refused each path that could leave.
        if safe_root not in destination.parents:
            raise ValueError(f"Unsafe path: {path}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content)


def _hash_tree(target: Path) -> str:
    digest = hashlib.sha256()
    for file in sorted(path for path in target.rglob("*") if path.is_file()):
        digest.update(str(file.relative_to(target)).encode())
        digest.update(b"\0")
        digest.update(file.read_bytes())
    return digest.hexdigest()
