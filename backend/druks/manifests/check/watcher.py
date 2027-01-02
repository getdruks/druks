"""The Watcher files."""

import ast
import json
from collections.abc import Iterator

from druks.manifests import spec
from druks.manifests.exceptions import Refusal

from .base import Check, FileCheck
from .script import PythonCheck
from .service import ClientCheck


class WatcherCheck(FileCheck):
    def check_contents(self) -> Iterator[Refusal]:
        watcher = self.manifest
        yield from self.check_service()
        yield from self.check_event()
        yield from self.check_schedule()
        if watcher.run:
            yield from PollCheck(self, "run", watcher.run).list_refusals()
        if watcher.watches in self.installation.secret_fields:
            yield from WatcherClientCheck(self, watcher, watcher.watches).list_refusals()

    def check_service(self) -> Iterator[Refusal]:
        """The watched service exists, and ``access`` fits it."""
        watcher = self.manifest
        if watcher.watches not in self.installation.secret_fields:
            yield self.refuse(
                "watches",
                f"'{watcher.watches}' names no service. Name a service of Druks or a Service file.",
            )
        elif watcher.watches in self.installation.sign_in_services:
            # A file with no ``access`` asks as one that names only the service.
            for entry in watcher.access or [watcher.watches]:
                slug, _, name = entry.partition(".")
                if slug != watcher.watches:
                    yield self.refuse(
                        "access",
                        f"'{entry}' names the service '{slug}', and the file watches "
                        f"'{watcher.watches}'. The watcher gets only the sign-in that the "
                        f"file polls. Name '{watcher.watches}', or remove the entry.",
                    )
                else:
                    yield from self.check_access_name(slug, name)
        elif watcher.access:
            yield self.refuse(
                "access",
                f"People do not sign in to '{watcher.watches}', and only a sign-in has "
                "'access'. Remove 'access'.",
            )

    def check_event(self) -> Iterator[Refusal]:
        name = self.manifest.emits.name
        first = self.installation.watchers[name]
        if name in self.installation.webhook_events:
            yield self.refuse(
                "emits.name",
                f"A webhook of Druks publishes the event '{name}'. Give the event of the "
                "watcher another name.",
            )
        elif first is not self.manifest:
            yield self.refuse(
                "emits.name",
                f"The Watcher file '{first.name}' emits the event '{name}' too. "
                "Give the event of this watcher another name.",
            )

    def check_schedule(self) -> Iterator[Refusal]:
        schedule = self.manifest.runs.on_schedule
        if not spec.is_cron(schedule):
            yield self.refuse(
                "runs.onSchedule",
                f"'{schedule}' is not a cron. Write five fields, such as '*/5 * * * *'.",
            )
        else:
            yield from self.check_date(schedule)


class WatcherClientCheck(ClientCheck):
    """A ``call`` and a ``poll`` get the same client. The client of a Service file has no
    watcher call, so the check refuses a ``call`` on a Service file of the check, loaded or
    not."""

    caller_kind = "watcher"
    takes_position = True
    service_key = "watches"
    sign_in_use = "polls each sign-in"
    card_use = "polls its card"
    advice = "Watch another service."

    def list_refusals(self) -> Iterator[Refusal]:
        if self.slug not in self.installation.service_files:
            yield from super().list_refusals()
        elif self.caller.call:
            yield self.refuse(
                "call",
                f"The client of the Service file '{self.slug}' has no watcher call. Remove "
                "'call', and in 'run' write Python that defines async def "
                "poll(client, position).",
            )

    def refuse_no_client(self) -> Refusal:
        return self.refuse(
            "watches",
            f"The service '{self.slug}' has no client, so a watcher cannot poll it. Watch "
            "another service.",
        )

    def check_use(self) -> Iterator[Refusal]:
        if self.caller.call:
            yield from self.check_call()


class PollCheck(PythonCheck):
    """The ``run`` of a watcher. It defines ``poll`` at its top level, with an ``async def`` or
    with an import. The check runs none of the code, so a package that is not installed and a
    ``with`` that does not fit ``poll`` fail at the first poll."""

    fix = "Write Python that defines async def poll(client, position)."

    def __init__(self, parent: Check, place: str, script: str) -> None:
        super().__init__(parent, place, script)
        # Each import that gives ``poll``, by its module and its name, as ruff names it.
        self.imports = []

    def list_refusals(self) -> Iterator[Refusal]:
        try:
            statements = ast.parse(self.script).body
        except (SyntaxError, RecursionError, MemoryError):
            pass
        else:
            yield from self.check_poll(statements)
        yield from super().list_refusals()

    def check_poll(self, statements: list[ast.stmt]) -> Iterator[Refusal]:
        is_defined = False
        for statement in statements:
            match statement:
                case ast.AsyncFunctionDef(name="poll"):
                    is_defined = True
                case ast.FunctionDef(name="poll", lineno=line):
                    is_defined = True
                    yield self.refuse(
                        "",
                        f"Line {line} defines poll with no async, and Druks awaits poll. "
                        f"{self.fix}",
                    )
                case ast.ImportFrom(module=module, names=names):
                    self.imports += [
                        f"{module}.{alias.name}"
                        for alias in names
                        if (alias.asname or alias.name) == "poll"
                    ]
        if not (is_defined or self.imports):
            yield self.refuse("", f"The code defines no poll at its top level. {self.fix}")

    def get_linter(self) -> list[str]:
        """Druks calls ``poll``, so ruff counts its import as used."""
        linter = super().get_linter()
        if not self.imports:
            return linter
        # The JSON of a list of names is a list of TOML too. Only ruff 0.7.0 and newer take
        # the setting, so a script with no such import does not give it.
        allowed = f"lint.pyflakes.allowed-unused-imports = {json.dumps(self.imports)}"
        return [*linter, "--config", allowed]
