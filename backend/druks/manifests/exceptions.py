from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar

from druks.durable.exceptions import FatalError
from druks.exceptions import DruksError, ValidationError

if TYPE_CHECKING:
    from druks import ui

    from .datastructures import EmptyNeed


@dataclass(frozen=True)
class Refusal:
    """``path`` is None when the reader has the file already. ``key`` is the place of the
    wrong value, such as ``steps.0.run``. ``line`` is the line that YAML names, and a
    refusal with a ``line`` has no ``key``."""

    reason: str
    key: str = ""
    line: int | None = None
    path: Path | None = None

    def __str__(self) -> str:
        line = f"line {self.line}" if self.line else None
        places = [str(place) for place in (self.path, line, self.key) if place]
        return ": ".join([*places, self.reason])

    @property
    def page_text(self) -> str:
        """For a page and for the problems of a release. Each file goes by its name, so that no
        page shows a path of the server."""
        return str(replace(self, path=self.path and Path(self.path.name)))


class ManifestError(DruksError):
    """Druks refuses a manifest file, or a change of one. Give ``refusals``, or the
    ``reason`` and ``key`` of one refusal with no file."""

    def __init__(
        self, reason: str = "", *, key: str = "", refusals: Sequence[Refusal] = ()
    ) -> None:
        self.refusals = list(refusals) or [Refusal(reason, key=key)]
        super().__init__("\n".join(map(str, self.refusals)))


class CandidateRefusedError(ManifestError):
    """Druks refused the files of a candidate for a release, and changed nothing. The refused
    release keeps the problems."""


class BuildFailedError(DruksError):
    """Druks could not load the files of a candidate for a reason that is not in them, such as
    a Python app that does not load. ``reason`` is a sentence."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"Druks could not check the files, and nothing changed. {reason}")


class ManifestFolderError(DruksError):
    """``druks apps install`` cannot read the files that a person named."""


class TableChangeError(DruksError):
    """Druks cannot change the table of a record to match its App file: a field changed
    its type or its link, or the rows in the table do not fit the change."""


class TableMismatchError(DruksError):
    """The table of a record does not match its App file, so Druks does not start."""


class StartRefusedError(DruksError):
    """Druks did not start a workflow of a file. ``needs`` is empty unless empty needs are
    the reason."""

    def __init__(self, reason: str, needs: list["EmptyNeed"]) -> None:
        super().__init__(reason)
        self.needs = needs


class StepCheckError(DruksError):
    """``druks check manifest --step`` did not run the step, because the step, the sample,
    or the person to run it as is wrong."""


class StepAsksPersonError(StepCheckError):
    """``name`` is ``<workflow>.<step>``."""

    def __init__(self, name: str) -> None:
        super().__init__(
            f"The step '{name}' asks a person, and nobody answers it at a command line. "
            "Name a step with 'run', 'instruction', 'uses' or 'call'."
        )


class ServiceFileError(DruksError):
    """A request of the client of a Service file failed. The message holds no secret of the
    card as the client sent it."""


class StepStoppedError(DruksError):
    """A person chose Stop at a step that waited for them, so the run ends at that step.
    ``answered_by`` is the username of that person, or empty."""

    def __init__(self, answered_by: str) -> None:
        super().__init__(f"Stopped by {answered_by or 'a person'}.")
        self.answered_by = answered_by


class ChangesRequestedError(DruksError):
    """A person asked for changes at a step that waited for them, so the run goes back to an
    earlier step. ``answered_by`` is the username of that person, or empty."""

    def __init__(self, answered_by: str, note: str) -> None:
        super().__init__(f"Changes requested by {answered_by or 'a person'}: {note}")
        self.answered_by = answered_by
        self.note = note


class NothingToAskError(DruksError):
    """Each value that an ``ask`` step names is empty, so the run ends at that step and asks
    nobody."""

    def __init__(self, step_name: str) -> None:
        super().__init__(f"The step '{step_name}' has nothing to ask.")


class WatcherNotConnectedError(FatalError):
    code = "service_not_connected"


class RowRefusedError(ValidationError):
    """Druks refused a value that a person, an event or a step gave for a row or a start.
    ``name`` is the value of the form to correct, or empty. ``links`` holds what the form
    offers beside the message, by name. A route answers ``status_code`` with ``detail``."""

    status_code: ClassVar[int] = 422

    def __init__(
        self, reason: str, *, name: str = "", links: "dict[str, ui.Link] | None" = None
    ) -> None:
        super().__init__(reason)
        self.name = name
        self.links = links or {}

    @property
    def detail(self) -> str | list[dict]:
        """With a name or a link, the shape of what FastAPI answers for a value that does not
        fit, so that the form marks the value."""
        if not self.name and not self.links:
            return str(self)
        issue = {"msg": str(self)}
        if self.name:
            issue["loc"] = ["body", self.name]
        for name, link in self.links.items():
            issue[name] = link.model_dump(mode="json", by_alias=True)
        return [issue]


class RowNotFoundError(RowRefusedError):
    """The id names no row that the caller sees. The message does not tell whether the row
    exists."""

    status_code = 404


class KeyTakenError(RowRefusedError):
    status_code = 409
