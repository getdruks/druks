"""``python -m druks.manifests.build``: a process that checks the files of a candidate, loads them
as a start of Druks does, and answers with the catalog of them or with what is wrong.

A load files each class of the files in the registries, the metadata and the signals of its
process, and runs the modules of each Python app. So a process that serves people cannot load
files that it does not run."""

import contextlib
import logging
import multiprocessing
import os
import sys
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from multiprocessing.connection import Connection

from pydantic import JsonValue, TypeAdapter

from druks import registry
from druks.apps import loader
from druks.apps.exceptions import AppNotProvided
from druks.catalog.files import FOLDER, FileSet, SourceFile
from druks.database import create_engine_from_url
from druks.exceptions import DruksError
from druks.settings import get_settings, list_disabled_apps, list_enabled_services

from . import check
from .exceptions import ManifestError, Refusal
from .files import ManifestFile
from .tables import list_refused_changes


@dataclass
class Build:
    """What the process answers: ``problems``, or ``error``, or the other four."""

    # The refusals of each file, by its name. The name is empty for a refusal of no one file.
    problems: dict[str, list[str]] = field(default_factory=dict)
    # Why Druks does not load at all. The files can be right.
    error: str = ""
    # The files of the release: the given ones and the watchers of the services.
    files: tuple[SourceFile, ...] = ()
    # The problems that the files before had already, as ``problems`` has them.
    kept: dict[str, list[str]] = field(default_factory=dict)
    # The catalog of the files, and the build and the druks.toml that it is of. Empty while a
    # problem that stays stops each start: the first start that loads the files describes them.
    stamp: str = ""
    rows: list[dict[str, JsonValue]] = field(default_factory=list)


GIVEN = TypeAdapter(tuple[FileSet, FileSet])
BUILD = TypeAdapter(Build)


def group_by_file(refusals: Iterable[Refusal], files: FileSet) -> dict[str, list[str]]:
    """The text of each refusal by the name of its file."""
    names = {file.file_name for file in files.own_files}
    problems = {}
    for refusal in refusals:
        name = str(refusal.path or "")
        if name in names:
            refusal = replace(refusal, path=None)
        else:
            name = ""
        problems.setdefault(name, []).append(refusal.page_text)
    return problems


def list_refused_tables() -> dict[str, list[str]]:
    """Why Druks cannot change the tables of an App file to match it, by the name of the
    file."""
    files = registry.get_definitions().files.files
    names = {file.name: file.file_name for file in files if file.kind == "App"}
    engine = create_engine_from_url(get_settings().database_url.get_secret_value())
    with contextlib.closing(engine.connect()) as connection:
        refusals = list_refused_changes(connection)
    return {names[app]: [refusal] for app, refusal in refusals.items()}


def send_check(answer: Connection, given: FileSet, before: FileSet) -> None:
    """Send the names of the right files of ``given`` and the problems that stay, or what the
    check raised."""
    given_files, files_before = (
        [ManifestFile.of_source(file) for file in files.own_files] for files in (given, before)
    )
    try:
        right, stays = check.check_change(given_files, files_before)
        answer.send(({path.name for path in right}, stays))
    except ManifestError as error:
        answer.send(error)
    except Exception as error:
        answer.send(error)
        # Only this process has the traceback, and it goes to the log from here.
        raise


def check_apart(given: FileSet, before: FileSet) -> tuple[set[str], list[Refusal]]:
    """What ``send_check`` answers in a copy of this process. The check imports each service
    that a file names, also one that only ``before`` or a wrong file names. The catalog has
    each service that this process imported, and a start imports only those of the files that
    it loads."""
    context = multiprocessing.get_context("fork")
    receiver, sender = context.Pipe(duplex=False)
    process = context.Process(target=send_check, args=(sender, given, before), daemon=True)
    process.start()
    # Now the copy alone holds this end, so its death ends the wait.
    sender.close()
    with receiver:
        answer = receiver.recv()
    process.join()
    match answer:
        case Exception():
            raise answer
    return answer


def build(given: FileSet, before: FileSet) -> Build:
    """Check and load ``given``, which takes the place of ``before``."""
    kept = {}
    try:
        # A file names the services and the events of the apps and the services.
        loader.register_enabled_apps(list_disabled_apps())
        loader.register_enabled_services(list_enabled_services())
        loader.discover_apps()
        right, stays = check_apart(given, before)
        kept = group_by_file(stays, given)
        wrong = {file.file_name for file in given.own_files if file.kind != "Agent"} - right
        # The load takes no Agent file, so a wrong one stops no start.
        FileSet.given = FileSet(
            tuple(
                file for file in given.files if file.origin != FOLDER or file.file_name not in wrong
            )
        )
        # The import loads the files, as the import of each process of Druks does.
        from druks.api.server import app  # noqa: PLC0415
        from druks.catalog import reader, writer  # noqa: PLC0415

        if problems := list_refused_tables():
            return Build(problems=problems)
        if wrong:
            return Build(files=given.files, kept=kept)
        rows = writer.dump(writer.describe(app))
    except ManifestError as error:
        return Build(problems=group_by_file(error.refusals, given))
    except AppNotProvided as error:
        # The check passed. An app that ``before`` did not have either was missing already.
        named, had = (
            {file.name for file in files.own_files if file.kind == "App"}
            for files in (given, before)
        )
        if gone := [name for name in error.names if name in had - named]:
            return Build(problems={"": str(AppNotProvided(gone)).splitlines()})
        return Build(files=given.files, kept=kept | {"": str(error).splitlines()})
    except DruksError as error:
        return Build(error=str(error))
    except Exception as error:
        logging.getLogger(__name__).exception("Druks cannot load")
        return Build(error=f"{type(error).__name__}: {error}")
    files = registry.get_definitions().files.files
    return Build(files=files, kept=kept, stamp=reader.get_stamp(), rows=rows)


def main() -> None:
    # An app can print while Python imports it. That text goes to the log, not to the answer.
    with os.fdopen(os.dup(sys.stdout.fileno()), "wb") as answer:
        os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
        # It loads what the worker loads. web loads no app.
        os.environ["DRUKS_ROLE"] = "worker"
        answer.write(BUILD.dump_json(build(*GIVEN.validate_json(sys.stdin.buffer.read()))))


if __name__ == "__main__":
    main()
