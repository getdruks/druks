import json
import os
import re
import subprocess
from abc import ABC, abstractmethod
from collections.abc import Iterator
from typing import ClassVar

from druks.manifests import constants
from druks.manifests.exceptions import ManifestError, Refusal

from .base import Check


class ScriptCheck(Check, ABC):
    """The check runs no line of the script."""

    language: ClassVar[str]
    # What a refusal of a script that does not parse tells the author to do.
    fix: ClassVar[str] = "Correct it."

    def __init__(self, parent: Check, place: str, script: str) -> None:
        super().__init__(parent, place)
        self.script = script

    def list_refusals(self) -> Iterator[Refusal]:
        if reason := self.find_syntax_error():
            yield self.refuse("", f"{reason} {self.fix}")
        elif self.installation.lint:
            yield from self.check_lint()

    @abstractmethod
    def find_syntax_error(self) -> str:
        """Why the script does not parse. Empty for a script that parses."""

    @abstractmethod
    def get_linter(self) -> list[str]:
        """A command that takes the script on stdin and writes its findings as JSON."""

    @abstractmethod
    def describe_finding(self, finding: dict) -> tuple[int, str]:
        """The line and the code of ``finding``."""

    def check_lint(self) -> Iterator[Refusal]:
        linter = self.get_linter()
        tool = linter[0]
        # No ``check``: a linter ends with an error code when it finds something.
        try:
            linted = subprocess.run(linter, input=self.script, capture_output=True, text=True)
        except FileNotFoundError as error:
            raise ManifestError(
                f"{tool} is not installed, and 'druks check manifest' lints each "
                f"{self.language} script with it. Install {tool}, or pass --no-lint."
            ) from error
        try:
            findings = json.loads(linted.stdout)
        except json.JSONDecodeError as error:
            reason = linted.stderr.strip().partition("\n")[0]
            raise ManifestError(
                f"{tool} did not lint the script of '{self.key}': {reason}. Install a newer "
                f"{tool}, or pass --no-lint."
            ) from error
        for finding in findings:
            line, code = self.describe_finding(finding)
            yield self.refuse("", f"Line {line}: {tool} {code}: {finding['message']}")


class BashCheck(ScriptCheck):
    language = "bash"

    def find_syntax_error(self) -> str:
        # The C locale, because the pattern below reads the English message of bash.
        parsed = subprocess.run(
            ["bash", "-n"],
            input=self.script,
            capture_output=True,
            text=True,
            env={**os.environ, "LC_ALL": "C"},
        )
        # bash also writes a warning about a script that parses. Only the exit
        # code says that it does not.
        if not parsed.returncode:
            return ""
        line, reason = re.search(r"line (\d+): (.*)", parsed.stderr).groups()
        return f"Line {line} is not bash: {reason}."

    def get_linter(self) -> list[str]:
        return constants.SHELLCHECK

    def describe_finding(self, finding: dict) -> tuple[int, str]:
        return finding["line"], f"SC{finding['code']}"


class PythonCheck(ScriptCheck):
    language = "python"

    def find_syntax_error(self) -> str:
        try:
            compile(self.script, self.key, "exec")
        except SyntaxError as error:
            return f"Line {error.lineno} is not Python: {error.msg}."
        except (RecursionError, MemoryError):
            return "The code holds too many expressions inside each other for Python to read."
        return ""

    def get_linter(self) -> list[str]:
        return constants.RUFF

    def describe_finding(self, finding: dict) -> tuple[int, str]:
        return finding["location"]["row"], finding["code"]
