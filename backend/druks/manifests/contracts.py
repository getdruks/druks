from typing import ClassVar

import pydantic

from druks.schemas import InstructionOutput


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
        if type(value) is dict:
            return {name: each for name, each in value.items() if name != "path"}
        return value
