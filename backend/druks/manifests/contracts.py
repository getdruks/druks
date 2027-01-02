import re
from typing import ClassVar

import pydantic
from pydantic_core import PydanticCustomError

from druks.schemas import InstructionOutput


def named(pattern: str, fix: str) -> pydantic.AfterValidator:
    """The check of a text that must match ``pattern``. The refusal says ``fix`` after the
    text."""

    def check(name: str) -> str:
        if not re.fullmatch(pattern, name):
            raise PydanticCustomError("name", "'{name}' {fix}", {"name": name, "fix": fix})
        return name

    return pydantic.AfterValidator(check)


class ManifestOutput(InstructionOutput):
    """The answer of an instruction of a manifest file, or a part of it."""

    model_config = pydantic.ConfigDict(serialize_by_alias=True)
    # The name and the title of the ``markdown`` output of an instruction, which Druks
    # keeps as the document of each call.
    document: ClassVar[tuple[str, str] | None] = None

    def to_result(self) -> dict:
        # DBOS keeps a step result with pickle, and pickle cannot find a class that
        # the loader makes. The result is thus plain JSON.
        return self.model_dump(mode="json")

    def to_artifact(self) -> dict[str, str]:
        if self.document:
            name, title = self.document
            content = self.model_dump()[name]
            if content:
                return {"kind": "markdown", "title": title, "content": content}
        return {}


class StoredFile(ManifestOutput):
    """A file that Druks stores, as a step reads it in a record. An answer that gives it
    back keeps the file."""

    model_config = pydantic.ConfigDict(from_attributes=True)

    id: str
    name: str
    size: int
    content_type: str

    @pydantic.model_validator(mode="before")
    @classmethod
    def drop_the_path(cls, value):
        # A script gets each file that it needs with the ``path`` of its copy, and can print
        # the file back. The model takes no key that it does not declare.
        if type(value) is dict:
            return {name: each for name, each in value.items() if name != "path"}
        return value
