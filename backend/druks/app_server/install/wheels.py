"""The Python packages in the app server: it builds the wheel of a source, and installs all
wheels of the installation beside Druks."""

import asyncio
import importlib
import io
import sys
import tarfile
import tempfile
from asyncio.subprocess import PIPE
from importlib.metadata import distributions
from pathlib import Path

from druks.app_server.exceptions import CallRefusedError

from .packages import get_package_name, normalize_package_name


async def install_wheels(
    source: bytes, wheels: dict[str, bytes], *, is_resolved: bool
) -> tuple[str, dict[str, bytes]]:
    """Build the wheel of ``source``, a tar of a repository, when there is one, and install it
    with ``wheels`` in this Python. Return the file name of the built wheel, and each wheel
    that the app server installed.

    One call of uv installs all packages, because a later call would replace a dependency of
    an earlier package with no error. The packages that Druks has keep their versions. With
    ``is_resolved``, ``wheels`` holds each dependency, and uv uses no network."""
    with tempfile.TemporaryDirectory() as name:
        folder = Path(name)
        built = ""
        if source:
            built = await _build_wheel(folder, source)
            # The new wheel takes the place of an older one of the same package.
            wheels = {
                wheel: content
                for wheel, content in wheels.items()
                if get_package_name(wheel) != get_package_name(built)
            }
        given = folder / "given"
        given.mkdir()
        for wheel, content in wheels.items():
            (given / wheel).write_bytes(content)
        if built:
            (folder / "built" / built).rename(given / built)
        names = {get_package_name(wheel.name) for wheel in given.iterdir()}
        versions = _list_installed_versions()
        pins = folder / "pins.txt"
        pins.write_text(
            "\n".join(f"{name}=={versions[name]}" for name in versions if name not in names)
        )
        await _run_command(
            "The app server cannot install the packages",
            *("uv", "pip", "install", "--python", sys.executable, "--no-build"),
            *("--constraint", str(pins), *(["--no-index"] if is_resolved else [])),
            *(str(wheel) for wheel in given.iterdir()),
        )
        importlib.invalidate_caches()
        added = [
            f"{name}=={version}"
            for name, version in _list_installed_versions().items()
            if name not in versions and name not in names
        ]
        if added:
            # uv has no command that downloads a wheel.
            await _run_command(
                "The app server cannot download the dependencies of the packages",
                *("uvx", "--python", sys.executable, "pip", "download", "--quiet"),
                *("--no-deps", "--only-binary", ":all:", "--dest", str(given), *added),
            )
        return built, {wheel.name: wheel.read_bytes() for wheel in given.iterdir()}


async def _build_wheel(folder: Path, source: bytes) -> str:
    try:
        with tarfile.open(fileobj=io.BytesIO(source)) as archive:
            archive.extractall(folder / "source", filter="data")
    except tarfile.TarError as error:
        raise CallRefusedError(
            422, "package_refused", f"The app server cannot unpack the repository: {error}"
        ) from error
    await _run_command(
        "The app server cannot build the package",
        *("uv", "build", "--wheel", "--python", sys.executable),
        *("--out-dir", str(folder / "built"), str(folder / "source")),
    )
    [wheel] = (folder / "built").glob("*.whl")
    return wheel.name


def _list_installed_versions() -> dict[str, str]:
    """The version of each package of this Python, by its name."""
    return {
        normalize_package_name(distribution.name): distribution.version
        for distribution in distributions()
    }


async def _run_command(failure: str, *command: str) -> None:
    process = await asyncio.create_subprocess_exec(*command, stdout=PIPE, stderr=PIPE)
    _, errors = await process.communicate()
    if process.returncode:
        raise CallRefusedError(
            422, "package_refused", f"{failure}: {errors.decode(errors='replace').strip()}"
        )
