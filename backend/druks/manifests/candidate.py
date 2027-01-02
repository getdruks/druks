import asyncio
import sys
from dataclasses import dataclass
from pathlib import Path

from druks.catalog.enums import MadeWith
from druks.catalog.files import FileSet
from druks.catalog.models import CatalogRecord, Release
from druks.database import session_scope

from .build import BUILD, GIVEN, Build
from .constants import BUILD_TIME_LIMIT
from .exceptions import BuildFailedError, CandidateRefusedError, Refusal


@dataclass(frozen=True)
class Candidate:
    """The files for the next release, and the files of the release that they change."""

    parent: FileSet
    files: FileSet
    made_with: MadeWith
    made_by: str | None = None

    @property
    def before(self) -> FileSet:
        """The files whose problems refuse nothing: those of the parent. The first read of the
        folder takes its Agent files too, because a wrong one never stopped a start."""
        if self.made_with != MadeWith.BOOT:
            return self.parent
        return self.parent.put([file for file in self.files.own_files if file.kind == "Agent"])

    async def install(self) -> str:
        """Load the files in a process of their own, then make them the current release.
        Return its id, which is that of the parent when the files are the same. Raise
        ``CandidateRefusedError`` when a file has a problem that ``before`` does not have,
        ``BuildFailedError`` when the process cannot say, and ``ReleaseMovedError`` when the
        parent is not the current release any more. None of them changes what is installed.

        The release commits here, in a session of its own, so that no transaction waits for
        the process."""
        if self.parent.release_id and self.files.digest == self.parent.digest:
            return self.parent.release_id
        built = await self._build()
        if built.problems:
            raise await self.refuse(built.problems)
        if built.error:
            raise BuildFailedError(built.error)
        async with session_scope() as session:
            release = await Release.install(
                session,
                FileSet(built.files),
                parent=self.parent.release_id,
                made_with=self.made_with,
                made_by=self.made_by,
                problems=built.kept or None,
            )
            if built.rows:
                await CatalogRecord.write(session, release.id, built.stamp, built.rows)
        return release.id

    async def refuse(self, problems: dict[str, list[str]]) -> CandidateRefusedError:
        """Keep ``problems``, the lines of each file by its name, with a refused release, and
        return the error that names them. The name is empty for a line of no one file.

        The refusal of the first folder names each of its YAML files, because each one waits
        for its install. Its Agent files become a release, or else the next start would take
        the file from each of their agents."""
        recorded = problems
        if self.made_with == MadeWith.BOOT:
            yaml_files = [file for file in self.files.own_files if file.kind != "Agent"]
            recorded = {file.file_name: [] for file in yaml_files} | problems
        async with session_scope() as session:
            await Release.refuse(
                session,
                recorded,
                parent=self.parent.release_id,
                made_with=self.made_with,
                made_by=self.made_by,
            )
            if self.before.digest != self.parent.digest:
                await Release.install(
                    session, self.before, parent=self.parent.release_id, made_with=self.made_with
                )
        return CandidateRefusedError(
            refusals=[
                Refusal(line, path=Path(name) if name else None)
                for name, lines in problems.items()
                for line in lines
            ]
        )

    async def _build(self) -> Build:
        """What ``druks.manifests.build`` answers on the files."""
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "druks.manifests.build",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
        )
        try:
            async with asyncio.timeout(BUILD_TIME_LIMIT):
                answer, _ = await process.communicate(GIVEN.dump_json((self.files, self.before)))
        except TimeoutError as error:
            raise BuildFailedError(
                f"The process that loads them took more than {BUILD_TIME_LIMIT} seconds."
            ) from error
        finally:
            # The process goes also when its caller does.
            # ast-grep-ignore: rule-2 -- 0 is the exit code of a good end.
            if process.returncode is None:
                process.kill()
        if process.returncode:
            raise BuildFailedError(
                f"The process that loads them ended with the exit code {process.returncode}. "
                "The log has its error."
            )
        return BUILD.validate_json(answer)
