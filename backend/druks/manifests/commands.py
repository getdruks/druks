"""``druks apps`` and the part of ``druks init-db`` that reads the first folder: what each
command prints."""

import argparse
import asyncio
from collections.abc import AsyncIterator, Coroutine, Iterator
from contextlib import asynccontextmanager
from pathlib import Path

from sqlalchemy import select

# A model names the models of these packages, and a command line loads no apps.
import druks.agents.models  # noqa: F401
import druks.teams.models  # noqa: F401
from druks.catalog.files import FileSet
from druks.catalog.models import Installation, Release
from druks.database import configure_session, create_async_engine_from_url, session_scope
from druks.exceptions import DruksError
from druks.settings import get_settings

from .exceptions import CandidateRefusedError
from .files import ManifestFile


def run(args: argparse.Namespace) -> int:
    """Do what ``args`` asks for and return the exit code."""
    actions = {
        "install": lambda: print_install([Path(path) for path in args.paths], is_whole=args.only),
        "export": lambda: print_export(Path(args.folder), args.release),
        "releases": print_releases,
    }
    try:
        return asyncio.run(_with_database(actions[args.action]()))
    except DruksError as error:
        raise SystemExit(f"druks apps {args.action}: {error}") from error


def read_first_folder(folder: Path) -> str:
    """Install the files of ``folder`` when nothing read them yet. Return what a person has to
    do while files of a refused folder are not installed, or nothing."""
    return asyncio.run(_with_database(_read_first_folder(folder)))


async def _with_database(action: Coroutine[None, None, int | str]) -> int | str:
    async with open_database():
        return await action


@asynccontextmanager
async def open_database() -> AsyncIterator[None]:
    """Give ``session_scope`` the database, for a command line."""
    engine = create_async_engine_from_url(get_settings().database_url.get_secret_value())
    configure_session(engine)
    try:
        yield
    finally:
        await engine.dispose()


async def _read_first_folder(folder: Path) -> str:
    await ManifestFile.install_first_folder(folder)
    async with session_scope() as session:
        refused = await Release.get_refused_folder(session)
    if not refused:
        return ""
    return "\n".join(
        [
            f"Druks refused the YAML files of {folder} when it first read them. These files are "
            f"not installed: {', '.join(sorted(filter(None, refused.problems)))}.",
            *list_lines(refused.problems),
            f"Correct them, then run `druks apps install {folder}` and `druks init-db`.",
        ]
    )


def list_lines(problems: dict[str, list[str]]) -> Iterator[str]:
    """Each line of the problems of a release, with the name of its file."""
    for name, lines in problems.items():
        for line in lines:
            yield f"    {name}: {line}" if name else f"    {line}"


async def print_install(paths: list[Path], *, is_whole: bool) -> int:
    try:
        before, release = await ManifestFile.install(paths, is_whole=is_whole)
    except CandidateRefusedError as error:
        async with session_scope() as session:
            current = await session.scalar(select(Installation.current_release))
        kept = f"Release {current} is current." if current else "There is no release yet."
        print(f"Refused. Nothing changed. {kept}\n\n{error}")
        return 1
    if release.id == before.release_id:
        print(f"Nothing changed. Release {release.id} has these files.")
        return 0
    async with session_scope() as session:
        changes = (await FileSet.of(session, release.id)).list_changes(before)
    for change, file in changes:
        print(f"{change} {file.file_name} ({file.kind} {file.name})")
    print(f"Release {release.id} is current.")
    problems = release.problems or {}
    if problems:
        print("These problems are not new, and they stay:")
        for line in list_lines(problems):
            print(line)
    # Druks leaves the agent of a wrong Agent file as it is, and starts.
    if any(not name.endswith(".md") for name in problems):
        print("Druks does not start until you correct them.")
        return 0
    # Nothing runs the name of a file.
    changed = {file.kind for change, file in changes if change != "Renamed"}
    if "App" in changed:
        print("Run `druks init-db`, which changes the tables of the App files. Then restart Druks.")
    elif changed:
        print("Restart Druks to run it.")
    if changed & {"App", "Workflow", "Step"}:
        print("The start cancels each live run of a workflow whose file changed.")
    return 0


async def print_export(folder: Path, release_id: str | None) -> int:
    async with session_scope() as session:
        release = await Release.get_live(session, release_id)
        files = await FileSet.of(session, release.id)
    files.write(folder)
    print(f"Wrote the {len(files.own_files)} files of release {files.release_id} to {folder}.")
    return 0


async def print_releases() -> int:
    async with session_scope() as session:
        releases = await Release.list_with_makers(session)
        # None when Druks refused the first install.
        current = await session.scalar(select(Installation.current_release))
    for release, username in releases:
        state = "current" if release.id == current else release.state
        print(
            f"{release.id}  {state:<8} {release.created_at:%Y-%m-%d %H:%M}  "
            f"by {username or 'Druks'} ({release.made_with})  from {release.parent_id or 'nothing'}"
        )
        for line in list_lines(release.problems or {}):
            print(line)
    return 0
