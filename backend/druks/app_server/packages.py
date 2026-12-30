"""The Python packages that ``druks apps install`` takes from Git repositories. Web fetches
the source, and keeps the wheels that a new app server builds from it. A later app server with
the same packages installs the same wheels. Web runs no code of a package."""

import asyncio
import base64
import hashlib
import importlib.metadata
import json
import os
import shutil
import tempfile
import zipfile
from asyncio.subprocess import PIPE
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from . import constants
from .exceptions import InstallError

_FETCH_SECONDS = 120


def get_release(digests: Iterable[str]) -> str:
    """The release of an app server: the version of Druks, and the wheels that the app server
    installed, by their digests."""
    version = importlib.metadata.version("druks")
    if listed := sorted(digests):
        return f"{version}+{hashlib.sha256(' '.join(listed).encode()).hexdigest()[:12]}"
    return version


def get_name(wheel: str) -> str:
    """The name of the package in the file name ``wheel``."""
    return normalize_name(wheel.split("-")[0])


def normalize_name(name: str) -> str:
    """The one form of a package name, in which ``Acme.Reports`` and ``acme_reports`` are the
    same package."""
    return name.lower().replace("_", "-").replace(".", "-")


def _get_folder(data_dir: Path) -> Path:
    return data_dir / constants.PACKAGES_FOLDER


def read_record(data_dir: Path) -> dict:
    """What the last install left: ``packages`` with the repository, the commit and the digest
    of the wheel of each one, ``wheels`` with the file name of each wheel by its digest, and
    the ``image`` of Druks that the wheels fit."""
    path = _get_folder(data_dir) / constants.PACKAGES_FILE
    if path.is_file():
        return json.loads(path.read_text())
    return {"image": "", "packages": [], "wheels": {}}


def save_record(data_dir: Path, record: dict) -> None:
    """Save ``record``, and delete each wheel that it does not name."""
    folder = _get_folder(data_dir)
    folder.mkdir(exist_ok=True)
    draft = folder / f"{constants.PACKAGES_FILE}.tmp"
    draft.write_text(json.dumps(record))
    # A start of web never reads a half of the file.
    draft.replace(folder / constants.PACKAGES_FILE)
    for path in folder.iterdir():
        if path.is_dir() and path.name not in record["wheels"]:
            shutil.rmtree(path, ignore_errors=True)


def get_digest(files: dict[str, str], disabled_apps: list[str]) -> str:
    """The digest that an app server gives in its health for ``files`` and ``disabled_apps``."""
    call = json.dumps([files, disabled_apps], sort_keys=True)
    return hashlib.sha256(call.encode()).hexdigest()


def list_folders(data_dir: Path, record: dict) -> list[Path]:
    """The folder of each package of ``record``, with the files of its wheel. The check of the
    manifest files looks there for the package that an App file names."""
    return [
        _get_folder(data_dir) / package["wheel"] / constants.UNPACKED_FOLDER
        for package in record["packages"]
    ]


def list_apps(folders: Iterable[Path]) -> set[str]:
    """The name of each Python app in ``folders``, by its entry point."""
    return {
        entry.name
        for distribution in importlib.metadata.distributions(path=[str(each) for each in folders])
        for entry in distribution.entry_points
        if entry.group == "druks.apps"
    }


def mark_changes(record: dict, old_record: dict) -> None:
    """Give each package of ``record`` the time when its code changed: now, unless
    ``old_record`` holds it with the same commit. Another build of a commit changes no code.
    Call it when web moves to the app server of ``record``, because a question of the code of before
    can come until then."""
    times = {
        (package["name"], package["commit"]): package.get("changed_at")
        for package in old_record["packages"]
    }
    now = datetime.now(UTC).isoformat()
    for package in record["packages"]:
        package["changed_at"] = times.get((package["name"], package["commit"]), now)


def read_changes(data_dir: Path, record: dict) -> dict[str, datetime]:
    """When the code of each Python module of ``record`` changed, by its dotted name. Two
    packages can share the first part of it."""
    return {
        ".".join(path.relative_to(folder).with_suffix("").parts): datetime.fromisoformat(
            package["changed_at"]
        )
        for package, folder in zip(record["packages"], list_folders(data_dir, record), strict=True)
        if package.get("changed_at")
        for path in folder.rglob("*")
    }


def find_frontend(folders: Iterable[Path], package: str) -> Path | None:
    """The built frontend of the app whose code is ``package``, a name that the app server gave."""
    if all(part.isidentifier() for part in package.split(".")):
        for folder in folders:
            dist = folder.joinpath(*package.split("."), "dist")
            if (dist / "entry.js").is_file():
                return dist


def read_wheels(data_dir: Path, record: dict, image: str) -> dict[str, bytes]:
    """The wheels of ``record`` that a new app server of ``image`` needs, by file name. After a
    change of the packages or of Druks, these are only the packages, and the app server finds their
    dependencies again."""
    digests = [package["wheel"] for package in record["packages"]]
    if is_resolved(record, image):
        digests = list(record["wheels"])
    return {
        record["wheels"][digest]: (
            _get_folder(data_dir) / digest / record["wheels"][digest]
        ).read_bytes()
        for digest in digests
    }


def is_resolved(record: dict, image: str) -> bool:
    """Whether the wheels of ``record`` hold each dependency for the Druks of ``image``. After
    a change of the packages they do not. Two images can have one version of Druks and other
    dependencies."""
    return record.get("image") == image


def remove_package(record: dict, name: str) -> dict:
    """``record`` without the package ``name``."""
    kept = [package for package in record["packages"] if package["name"] != normalize_name(name)]
    if len(kept) == len(record["packages"]):
        names = ", ".join(package["name"] for package in kept) or "none"
        raise InstallError(
            f"No install added the package {name}. The packages of this installation: {names}."
        )
    # With no package left, no wheel is left.
    wheels = record["wheels"] if kept else {}
    return record | {"image": "", "packages": kept, "wheels": wheels}


def drop_repository(record: dict, repository: str) -> dict:
    """``record`` without the package of ``repository``, for a new commit of it, which can
    have another name."""
    kept = [package for package in record["packages"] if package["repository"] != repository]
    return record | {"image": "", "packages": kept}


def save_wheels(
    data_dir: Path, record: dict, wheels: dict[str, bytes], source: dict | None, image: str
) -> dict:
    """Save ``wheels``, all that a new app server of ``image`` installed, and return the record
    of them. ``source`` is the package that the app server built: its repository, its commit,
    and the file name of its wheel. The record of now stays until ``save_record``."""
    folder = _get_folder(data_dir)
    folder.mkdir(exist_ok=True)
    digests = {name: hashlib.sha256(wheel).hexdigest() for name, wheel in wheels.items()}
    packages = record["packages"]
    if source:
        name = get_name(source["wheel"])
        packages = [package for package in packages if package["name"] != name]
        packages = [*packages, source | {"name": name, "wheel": digests[source["wheel"]]}]
    unpacked = {package["wheel"] for package in packages}
    for name, wheel in wheels.items():
        if Path(name).name != name or not name.endswith(".whl"):
            raise InstallError(f"The app server gave a wheel with the name {name!r}.")
        with tempfile.TemporaryDirectory(dir=folder, ignore_cleanup_errors=True) as draft:
            made = Path(draft) / "wheel"
            made.mkdir()
            (made / name).write_bytes(wheel)
            if digests[name] in unpacked:
                with zipfile.ZipFile(made / name) as archive:
                    archive.extractall(made / constants.UNPACKED_FOLDER)
            target = folder / digests[name]
            # An install that failed can leave the wheel here, with no files beside it.
            shutil.rmtree(target, ignore_errors=True)
            made.rename(target)
    return {
        "image": image,
        "packages": sorted(packages, key=lambda package: package["name"]),
        "wheels": {digest: name for name, digest in digests.items()},
    }


async def fetch_source(repository: str, commit: str, token: str) -> bytes:
    """The files of ``commit`` of ``repository``, as a tar. ``token`` opens a private
    repository, and nothing saves it."""
    if len(commit) not in (40, 64) or not set(commit) <= set("0123456789abcdef"):
        raise InstallError(
            f"{commit!r} is not a full commit id. Give all of its characters, as "
            "`git rev-parse HEAD` prints them."
        )
    address = urlsplit(repository)
    if address.scheme not in ("https", "http", "file") or "@" in address.netloc:
        raise InstallError(
            "Give the repository as an https:// address with no user and no password. For a "
            "private repository, give a token to --token-stdin."
        )
    environment = os.environ | {"GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}
    if token:
        # The environment, because each user of the machine can read the arguments of a
        # process. Git takes any user name with a token. It must not follow a redirect,
        # because the header would go to the other server.
        login = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        environment |= {
            "GIT_CONFIG_COUNT": "2",
            "GIT_CONFIG_KEY_0": "http.extraHeader",
            "GIT_CONFIG_VALUE_0": f"Authorization: Basic {login}",
            "GIT_CONFIG_KEY_1": "http.followRedirects",
            "GIT_CONFIG_VALUE_1": "false",
        }

    async def run_git(*arguments: str) -> bytes:
        process = await asyncio.create_subprocess_exec(
            "git", *arguments, cwd=folder, env=environment, stdout=PIPE, stderr=PIPE
        )
        try:
            output, errors = await process.communicate()
        finally:
            # ast-grep-ignore: rule-2 -- 0 is the code of a process that ended well.
            if process.returncode is None:
                process.kill()
        if process.returncode:
            raise InstallError(
                f"Git cannot get the commit {commit} of {repository}: "
                f"{errors.decode(errors='replace').strip()}"
            )
        return output

    with tempfile.TemporaryDirectory() as folder:
        try:
            async with asyncio.timeout(_FETCH_SECONDS):
                await run_git("init", "--quiet")
                try:
                    await run_git("fetch", "--quiet", "--depth=1", "--", repository, commit)
                except InstallError as error:
                    # An older server gives only the commits that a branch or a tag names.
                    if "unadvertised object" not in str(error):
                        raise
                    refs = ("+refs/heads/*:refs/remotes/origin/*", "+refs/tags/*:refs/tags/*")
                    await run_git("fetch", "--quiet", "--", repository, *refs)
                source = await run_git("archive", "--format=tar", commit)
        except TimeoutError as error:
            raise InstallError(
                f"Git did not get {repository} in {_FETCH_SECONDS} seconds. Make sure that the "
                "machine of Druks reaches the server, then run the command again."
            ) from error
    check_size([source])
    return source


def check_size(files: Iterable[bytes]) -> None:
    """Refuse ``files`` that are too large for one signed call, which is in memory as a
    whole."""
    size = sum(len(file) for file in files)
    if size > constants.MAX_PACKAGES_BYTES:
        raise InstallError(
            f"The packages have {size // 1024**2} MB, and an app server takes at most "
            f"{constants.MAX_PACKAGES_BYTES // 1024**2} MB. Remove large files or "
            "dependencies from the package."
        )
