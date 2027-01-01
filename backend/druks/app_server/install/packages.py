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
from typing import Self
from urllib.parse import urlsplit

from druks.app_server import constants
from druks.app_server.exceptions import InstallError

_FETCH_SECONDS = 120


def get_release_name(wheel_digests: Iterable[str]) -> str:
    """The release of an app server: the version of Druks, and the wheels that the app server
    installed, by their digests."""
    version = importlib.metadata.version("druks")
    if listed := sorted(wheel_digests):
        return f"{version}+{hashlib.sha256(' '.join(listed).encode()).hexdigest()[:12]}"
    return version


def get_package_name(wheel_name: str) -> str:
    """The name of the package in the file name ``wheel_name``."""
    return normalize_package_name(wheel_name.split("-")[0])


def normalize_package_name(name: str) -> str:
    """The one form of a package name, in which ``Acme.Reports`` and ``acme_reports`` are the
    same package."""
    return name.lower().replace("_", "-").replace(".", "-")


class PackageRecord:
    """The packages of an install: ``packages`` with the repository, the commit and the digest of
    the wheel of each one, ``wheels`` with the file name of each wheel by its digest, and the
    ``image`` of Druks that the wheels fit. ``save`` makes it the record of the installation."""

    def __init__(
        self, data_dir: Path, *, image: str, packages: list[dict], wheels: dict[str, str]
    ) -> None:
        self.data_dir = data_dir
        self.image = image
        self.packages = packages
        self.wheels = wheels

    @classmethod
    def read(cls, data_dir: Path) -> Self:
        """What the last install left."""
        path = data_dir / constants.PACKAGES_FOLDER / constants.PACKAGES_FILE
        if path.is_file():
            return cls(data_dir, **json.loads(path.read_text()))
        return cls(data_dir, image="", packages=[], wheels={})

    @property
    def folder(self) -> Path:
        return self.data_dir / constants.PACKAGES_FOLDER

    def save(self) -> None:
        """Save the record, and delete each wheel that it does not name."""
        self.folder.mkdir(exist_ok=True)
        draft = self.folder / f"{constants.PACKAGES_FILE}.tmp"
        draft.write_text(
            json.dumps({"image": self.image, "packages": self.packages, "wheels": self.wheels})
        )
        # A start of web never reads a half of the file.
        draft.replace(self.folder / constants.PACKAGES_FILE)
        for path in self.folder.iterdir():
            if path.is_dir() and path.name not in self.wheels:
                shutil.rmtree(path, ignore_errors=True)

    def list_folders(self) -> list[Path]:
        """The folder of each package, with the files of its wheel. The check of the manifest
        files looks there for the package that an App file names."""
        return [
            self.folder / package["wheel"] / constants.UNPACKED_FOLDER for package in self.packages
        ]

    def set_code_change_times(self, old_record: Self) -> None:
        """Give each package the time when its code changed: now, unless ``old_record`` holds it
        with the same commit. Another build of a commit changes no code. Call it when web moves
        to the app server of this record, because a question of the code of before can come until
        then."""
        times = {
            (package["name"], package["commit"]): package.get("changed_at")
            for package in old_record.packages
        }
        now = datetime.now(UTC).isoformat()
        for package in self.packages:
            package["changed_at"] = times.get((package["name"], package["commit"]), now)

    def read_code_change_times(self) -> dict[str, datetime]:
        """When the code of each Python module of the packages changed, by its dotted name. Two
        packages can share the first part of it."""
        return {
            ".".join(path.relative_to(folder).with_suffix("").parts): datetime.fromisoformat(
                package["changed_at"]
            )
            for package, folder in zip(self.packages, self.list_folders(), strict=True)
            if package.get("changed_at")
            for path in folder.rglob("*")
        }

    def is_resolved(self, image: str) -> bool:
        """Whether the wheels hold each dependency for the Druks of ``image``. After a change of
        the packages they do not. Two images can have one version of Druks and other
        dependencies."""
        return self.image == image

    def read_wheels(self, image: str) -> dict[str, bytes]:
        """The wheels that a new app server of ``image`` needs, by file name. After a change of
        the packages or of Druks, these are only the packages, and the app server finds their
        dependencies again."""
        digests = [package["wheel"] for package in self.packages]
        if self.is_resolved(image):
            digests = list(self.wheels)
        return {
            self.wheels[digest]: (self.folder / digest / self.wheels[digest]).read_bytes()
            for digest in digests
        }

    def without_package(self, name: str) -> Self:
        """A record without the package ``name``."""
        kept = [
            package for package in self.packages if package["name"] != normalize_package_name(name)
        ]
        if len(kept) == len(self.packages):
            names = ", ".join(package["name"] for package in kept) or "none"
            raise InstallError(
                f"No install added the package {name}. The packages of this installation: {names}."
            )
        # With no package left, no wheel is left.
        return type(self)(
            self.data_dir, image="", packages=kept, wheels=self.wheels if kept else {}
        )

    def without_repository(self, repository: str) -> Self:
        """A record without the package of ``repository``, for a new commit of it, which can have
        another name."""
        kept = [package for package in self.packages if package["repository"] != repository]
        return type(self)(self.data_dir, image="", packages=kept, wheels=self.wheels)

    def save_wheels(self, wheels: dict[str, bytes], built_package: dict | None, image: str) -> Self:
        """Save ``wheels``, all that a new app server of ``image`` installed, and return the record
        of them. ``built_package`` is the package that the app server built: its repository, its
        commit, and the file name of its wheel. The record of the installation stays until
        ``save``."""
        self.folder.mkdir(exist_ok=True)
        digests = {name: hashlib.sha256(wheel).hexdigest() for name, wheel in wheels.items()}
        packages = self.packages
        if built_package:
            name = get_package_name(built_package["wheel"])
            packages = [package for package in packages if package["name"] != name]
            packages = [
                *packages,
                built_package | {"name": name, "wheel": digests[built_package["wheel"]]},
            ]
        unpacked = {package["wheel"] for package in packages}
        for name, wheel in wheels.items():
            if Path(name).name != name or not name.endswith(".whl"):
                raise InstallError(f"The app server gave a wheel with the name {name!r}.")
            with tempfile.TemporaryDirectory(dir=self.folder, ignore_cleanup_errors=True) as draft:
                made = Path(draft) / "wheel"
                made.mkdir()
                (made / name).write_bytes(wheel)
                if digests[name] in unpacked:
                    with zipfile.ZipFile(made / name) as archive:
                        archive.extractall(made / constants.UNPACKED_FOLDER)
                target = self.folder / digests[name]
                # An install that failed can leave the wheel here, with no files beside it.
                shutil.rmtree(target, ignore_errors=True)
                made.rename(target)
        return type(self)(
            self.data_dir,
            image=image,
            packages=sorted(packages, key=lambda package: package["name"]),
            wheels={digest: name for name, digest in digests.items()},
        )


def get_files_digest(file_texts: dict[str, str], disabled_apps: list[str]) -> str:
    """The digest that an app server gives in its health for ``file_texts`` and
    ``disabled_apps``."""
    content = json.dumps([file_texts, disabled_apps], sort_keys=True)
    return hashlib.sha256(content.encode()).hexdigest()


def list_python_apps(package_folders: Iterable[Path]) -> set[str]:
    """The name of each Python app in ``package_folders``, by its entry point."""
    return {
        entry.name
        for distribution in importlib.metadata.distributions(
            path=[str(each) for each in package_folders]
        )
        for entry in distribution.entry_points
        if entry.group == "druks.apps"
    }


def find_frontend(package_folders: Iterable[Path], python_package: str) -> Path | None:
    """The built frontend of the app whose code is ``python_package``, a name that the app server
    gave."""
    if all(part.isidentifier() for part in python_package.split(".")):
        for folder in package_folders:
            dist = folder.joinpath(*python_package.split("."), "dist")
            if (dist / "entry.js").is_file():
                return dist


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
    check_packages_size([source])
    return source


def check_packages_size(contents: Iterable[bytes]) -> None:
    """Refuse ``contents`` that are too large for one signed call, which is in memory as a
    whole."""
    size = sum(len(content) for content in contents)
    if size > constants.MAX_PACKAGES_BYTES:
        raise InstallError(
            f"The packages have {size // 1024**2} MB, and an app server takes at most "
            f"{constants.MAX_PACKAGES_BYTES // 1024**2} MB. Remove large files or "
            "dependencies from the package."
        )
