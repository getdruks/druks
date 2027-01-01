from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar, Self

from druks.accounts.models import Account
from druks.catalog import Catalog
from druks.db import atomic, db_session
from druks.durable.models import Run
from druks.durable.reads import get_subject_status, get_subject_statuses
from druks.durable.schemas import SubjectSummary
from druks.events.models import Event
from druks.exceptions import ObjectNotFound
from druks.models import StoredSubject, snake_name
from druks.registry import _SubjectApp, get_app_by_module

if TYPE_CHECKING:
    from druks.durable.schemas import SubjectStatus
    from druks.workflows import Workflow


@dataclass(frozen=True, slots=True, kw_only=True)
class Subject:
    """What a run is about, as identity alone — a pull request, a conversation.
    Subclass it: the class name is the subject type, so ``PullRequest`` is
    ``pull_request``, and the id is the whole record — ``owner/repo#7`` is what a
    run, an event, or a read is keyed by, and what the subject shows itself as. The app
    that defines the class is part of the key, so two apps can each define a
    ``PullRequest``. An app that also keeps a row of its own subclasses
    ``StoredSubject`` instead."""

    subject_type: ClassVar[str]
    subject_app = _SubjectApp()
    # The account that a subject belongs to. A subject that is no row belongs to no
    # account. Only a sign-in, ``Connection``, gives an ``owner_id``, because Druks finds
    # its account in the vault. Druks refuses another class that gives one.
    owner_id: ClassVar[None] = None

    id: str

    def __init_subclass__(cls, **kwargs: Any) -> None:
        # Explicit args: ``slots=True`` rebuilds this class, leaving a zero-arg
        # ``super()`` bound to the one it replaced.
        super(Subject, cls).__init_subclass__(**kwargs)
        cls.subject_type = snake_name(cls.__name__)

    @property
    def identity(self) -> dict[str, Any]:
        return {"app": self.subject_app, "type": self.subject_type, "id": self.id}

    def __str__(self) -> str:
        """How the subject shows itself. An identity-only subject is already named by
        its id: "owner/repo#7" is the handle, not a surrogate key."""
        return self.id

    @property
    def key(self) -> str:
        return str(self)

    def is_visible_to(self, account: Account | None) -> bool:
        """Whether ``account`` sees this subject. A class with no ``owner_id`` shows each
        subject to every account. A class with one shows a subject only to its owner, and
        a subject with an empty owner, such as the sign-in of a service itself, only to a
        caller with no account."""
        # The class decides, and a class gives its ``owner_id`` as a property.
        # ast-grep-ignore: rule-2
        return type(self).owner_id is None or self.owner_id == (account and account.id)

    async def list_related_subjects(
        self, account: Account | None
    ) -> "Sequence[Subject | StoredSubject]":
        """The other subjects that ``account`` sees and whose facts ``SubjectActivity``
        shows with the facts of this one. A subject has none by default."""
        return []

    async def announce(self, topic: str, **facts: Any) -> None:
        """Record and deliver a domain fact. The event and every subscriber's writes
        commit together, or none does."""
        async with atomic():
            await Event.announce(db_session(), self, topic, facts)

    @classmethod
    async def get_or_none(cls, id: str) -> Self | None:
        """The subject this id names. Ids reach the read side as free text off a URL,
        so override to return None for a shape this subject could never wear."""
        return cls(id=id)

    @classmethod
    async def get(cls, id: str) -> Self:
        """The subject this id names. A shape it could never wear raises
        ``ObjectNotFound``, which a route answers with 404 and a page with an empty
        state."""
        if subject := await cls.get_or_none(id):
            return subject
        raise ObjectNotFound(cls.subject_type.replace("_", " "), {"id": id})

    def get_summary(self) -> SubjectSummary:
        """The header the platform's own screens show. An app with its own frontend
        overrides it to add the fields that frontend reads."""
        return SubjectSummary.model_validate(self)

    @classmethod
    async def list_summaries(cls, account: Account | None) -> Sequence[SubjectSummary]:
        """The subjects on this class's board, newest movement first, each as its
        summary. ``account`` is the caller, or None when there is no caller. A shared
        board ignores it. Returns a covariant ``Sequence`` so an app can return
        a ``list`` of its own ``SubjectSummary`` subclass. Required once a workflow
        declares it."""
        raise NotImplementedError(
            f"a workflow declares {cls.__name__}, so it needs a list_summaries()"
        )

    @classmethod
    def _list_app_workflows(cls) -> "list[type[Workflow]]":
        """The workflows of the app this class belongs to. Its reads count their runs,
        so another app's run on the same subject does not show."""
        return get_app_by_module(cls.__module__).workflows.all()

    async def get_status(self, *, workflow: "type[Workflow] | None" = None) -> "SubjectStatus":
        """Where this subject stands across its app's workflows or for ``workflow`` alone.
        A question for the caller comes first, then another open question, then work in
        progress, then a failure."""
        if workflow:
            workflows = [workflow]
        else:
            workflows = self._list_app_workflows()
        session = db_session()
        return await get_subject_status(
            session,
            self.subject_app,
            self.subject_type,
            self.id,
            workflows=workflows,
            account=await Account.get_current(session),
        )

    @classmethod
    async def get_statuses(cls, subject_ids: Sequence[str]) -> "dict[str, SubjectStatus]":
        """Where a whole board stands, keyed by subject id — one read for the whole
        board, so a page listing subjects does not ask once per row."""
        session = db_session()
        return await get_subject_statuses(
            session,
            cls.subject_app,
            cls.subject_type,
            list(subject_ids),
            workflows=cls._list_app_workflows(),
            account=await Account.get_current(session),
        )

    @classmethod
    async def list_open(
        cls, *, limit: int = 50, workflows: "Sequence[type[Workflow]] | None" = None
    ) -> list[Self]:
        """The subjects of this class whose status is still open — still going, or failed
        and wanting the operator. It counts the runs of its app's workflows,
        or of ``workflows`` when given. What an app's active view lists when the subject
        is identity alone; a subject with rows of its own lists them with
        ``StoredSubject.list_open``."""
        # An empty list counts no runs, so only None means the class's own app.
        if workflows is None:  # ast-grep-ignore: rule-2
            workflows = cls._list_app_workflows()
        open_ids = await db_session().scalars(
            Run.open_subject_ids(
                cls.subject_app,
                cls.subject_type,
                await Catalog.current(db_session()),
                workflows=[workflow.kind for workflow in workflows],
            ).limit(limit)
        )
        return [cls(id=subject_id) for subject_id in open_ids]
