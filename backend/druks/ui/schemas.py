from collections.abc import Iterator

from pydantic import Field, model_validator

from druks.schemas import Schema

from .blocks import (
    Action,
    Block,
    Columns,
    Form,
    Link,
    Menu,
    Part,
    SubjectStatus,
    Watched,
    iter_parts,
)
from .fields import Field as PageField


class Page(Schema):
    """One screen, as a page function projects it. The shared dashboard renders
    it, and rereads it when a subject in ``follows`` or ``status`` changes."""

    title: str
    description: str = ""
    status: SubjectStatus | None = None
    parents: list[Link] = Field(default_factory=list)
    controls: list[Action | Link | Menu] = Field(default_factory=list)
    filters: list[PageField] = Field(default_factory=list)
    blocks: list[Block] = Field(default_factory=list)
    follows: Watched = None

    def __init__(self, title: str, **data):
        super().__init__(title=title, **data)

    @model_validator(mode="after")
    def _blocks_sit_where_they_work(self) -> "Page":
        regions: set[str] = set()
        followed = bool(self.follows or self.status)
        if self.status:
            self.status.check_placement(followed=followed, regions=regions)
        for part in [*self.parents, *self.controls, *self.blocks]:
            part.check_placement(followed=followed, regions=regions)
        if sum(form.layout == "inplace" for form in self.iter_parts(Form)) > 1:
            raise ValueError("The page has more than one inplace form. Give it only one.")
        splits = [part for part in self.iter_parts(Columns) if part.layout == "split"]
        sole = self.blocks[0] if len(self.blocks) == 1 else None
        if splits and not (len(splits) == 1 and sole is splits[0]):
            raise ValueError(
                "Columns layout='split' is the page: two panes, a list and what it opened. "
                "It cannot sit beside another block or inside one."
            )
        return self

    def iter_parts(self, *kinds: type[Part]) -> Iterator[Part]:
        """Every block, value, and control of ``kinds`` on the page, however deep,
        in the order the page holds them."""
        return iter_parts([self], *kinds)

    def subjects(self) -> list[tuple[str, str]]:
        """The ``(subject_type, subject_id)`` of every status and gate on the page,
        however deep. A read gets where the work on each of them stands."""
        subjects = [subject for block in self.blocks for subject in block.subjects()]
        if self.status:
            subject = self.status.subject
            subjects.append((subject.subject_type, subject.subject_id))
        return subjects
