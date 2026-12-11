import pydantic


class ManifestInput(pydantic.BaseModel):
    """The input of a workflow of a manifest file."""

    model_config = pydantic.ConfigDict(serialize_by_alias=True)


class Edit(pydantic.BaseModel):
    """The body of an edit. It refuses a field that is not editable. If the edit
    dropped that field, the caller would think that the edit wrote it."""

    model_config = pydantic.ConfigDict(serialize_by_alias=True, extra="forbid")


class ListQuery(pydantic.BaseModel):
    """The query of a list. It refuses an argument that it does not name, such as a
    ``key`` for a record with no key field. If the list dropped it, the caller would read
    every row as the rows of that key."""

    model_config = pydantic.ConfigDict(extra="forbid")

    limit: int = pydantic.Field(50, ge=1, le=200, description="At most this many rows.")
    before: int | None = pydantic.Field(
        None,
        ge=1,
        description="Only the rows older than this id. Give the next_cursor of the last "
        "answer to read the next part.",
    )
