import logging
from collections.abc import Sequence
from datetime import datetime
from typing import Self

import sqlalchemy
from sqlalchemy import ForeignKey, and_, or_, select, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from druks.accounts.models import Account
from druks.agents.models import Agent
from druks.chat.models import Conversation, Message
from druks.core.models import Uuid7Pk
from druks.exceptions import ObjectNotFound, ValidationError
from druks.lessons.constants import LESSONS_CAP
from druks.lessons.enums import LessonState
from druks.lessons.threat_patterns import scan_for_threats
from druks.models import Model

logger = logging.getLogger(__name__)


class Lesson(Model, Uuid7Pk):
    """A short rule that a person taught a saved agent. Each call reads the accepted ones."""

    __tablename__ = "agent_lessons"
    __table_args__ = (sqlalchemy.Index("agent_lessons_agent_idx", "agent_id", "state"),)

    agent_id: Mapped[str] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"))
    text: Mapped[str]
    state: Mapped[str] = mapped_column(default=LessonState.PROPOSED)
    # Accepting this lesson retires these accepted lessons.
    replaces: Mapped[list[str]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )
    conversation_id: Mapped[str | None] = mapped_column(
        ForeignKey("chat_conversations.id", ondelete="SET NULL")
    )
    corrected_by: Mapped[str] = mapped_column(ForeignKey("accounts.id", ondelete="RESTRICT"))
    # A withdrawal by Druks records the person who made the correction.
    decided_by: Mapped[str | None] = mapped_column(
        ForeignKey("accounts.id", ondelete="RESTRICT"), default=None
    )
    decided_at: Mapped[datetime | None] = mapped_column(default=None)
    # None for a lesson that a newer one replaced: the newer lesson's decided_by says who.
    retired_by: Mapped[str | None] = mapped_column(
        ForeignKey("accounts.id", ondelete="RESTRICT"), default=None
    )
    retired_at: Mapped[datetime | None] = mapped_column(default=None)
    # The owner wrote this text.
    is_edited: Mapped[bool] = mapped_column(default=False)
    # The first tool call of the conversation that read outside content. It flags the
    # lesson: outside content can carry instructions, so no chat answer decides it.
    outside_read: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True), default=None)
    created_at: Mapped[datetime] = mapped_column(default=Model.utc_now)

    @property
    def is_flagged(self) -> bool:
        return bool(self.outside_read)

    @classmethod
    async def list_for_agent(
        cls,
        session: AsyncSession,
        agent: Agent,
        *,
        states: Sequence[LessonState] = (LessonState.ACCEPTED,),
    ) -> list[Self]:
        """Oldest first. A draft reads the lessons of the agent that it edits."""
        return list(
            await session.scalars(
                select(cls)
                .where(cls.agent_id == (agent.published_id or agent.id), cls.state.in_(states))
                .order_by(cls.created_at, cls.id)
            )
        )

    @classmethod
    async def list_unnoticed_proposals(cls, session: AsyncSession, agent: Agent) -> list[Self]:
        """The proposals of other people that no conversation of the owner showed yet."""
        return list(
            await session.scalars(
                select(cls)
                .where(
                    cls.agent_id == agent.id,
                    cls.state == LessonState.PROPOSED,
                    cls.corrected_by != agent.owner_id,
                    ~select(Message.id)
                    .join(Conversation, Conversation.id == Message.conversation_id)
                    .where(Message.lesson_id == cls.id, Conversation.account_id == agent.owner_id)
                    .exists(),
                )
                .order_by(cls.created_at, cls.id)
            )
        )

    @classmethod
    async def propose(
        cls,
        session: AsyncSession,
        *,
        agent_id: str,
        text: str,
        corrected_by: str,
        conversation_id: str | None = None,
        replaces: Sequence[str] = (),
        outside_read: dict | None = None,
    ) -> Self:
        """Another person's proposal stays unsent until that person sends it to the owner."""
        if threats := scan_for_threats(text):
            raise ValidationError(f"The text holds what the scan blocks: {', '.join(threats)}.")
        lessons = await cls._list_known(session, agent_id=agent_id, corrected_by=corrected_by)
        if repeated := cls._get_same_rule(lessons, text):
            raise ValidationError(
                f"A lesson with this rule is {repeated.state} already. Propose another rule."
            )
        accepted = {lesson.id: lesson for lesson in lessons if lesson.state == LessonState.ACCEPTED}
        if any(lesson_id not in accepted for lesson_id in replaces):
            raise ValidationError(
                "A proposal replaces only accepted lessons of its agent. Name them by id."
            )
        if len(set(replaces)) < len(replaces):
            raise ValidationError(
                "The proposal names a lesson that it replaces more than once. Name each "
                "lesson once."
            )
        state = LessonState.PROPOSED
        if corrected_by != await session.scalar(select(Agent.owner_id).where(Agent.id == agent_id)):
            state = LessonState.UNSENT
        lesson = cls(
            agent_id=agent_id,
            text=text,
            state=state,
            replaces=list(replaces),
            conversation_id=conversation_id,
            corrected_by=corrected_by,
            outside_read=outside_read,
        )
        cls.check_cap(
            [lesson, *(kept for kept_id, kept in accepted.items() if kept_id not in replaces)]
        )
        session.add(lesson)
        await session.flush()
        return lesson

    async def accept(
        self, session: AsyncSession, *, decided_by: Account, text: str | None = None
    ) -> None:
        """Retires the lessons that it replaces. A different ``text`` marks the lesson edited."""
        replaced = await self._accept(session, decided_by=decided_by, text=text)
        logger.info(
            "Lesson %s of agent %s is accepted. Edited: %s. It replaces %d lessons of %d "
            "characters with %d.",
            self.id,
            self.agent_id,
            self.is_edited,
            len(replaced),
            sum(len(lesson.text) for lesson in replaced),
            len(self.text),
        )

    async def _accept(
        self, session: AsyncSession, *, decided_by: Account, text: str | None = None
    ) -> list["Lesson"]:
        """Returns the lessons that it retired."""
        accepted = await self._lock_accepted(session)
        self._check_proposed()
        if text and text != self.text:
            self.text = text
            self.is_edited = True
        if threats := scan_for_threats(self.text):
            raise ValidationError(
                f"The text holds what the scan blocks: {', '.join(threats)}. Every call of the "
                "agent reads the lesson. Rewrite it without them."
            )
        if any(lesson_id not in accepted for lesson_id in self.replaces):
            raise ValidationError(
                "The lessons that this proposal replaces changed after it was proposed. Decline "
                "it, and a later review can propose its rule again."
            )
        replaced = [accepted.pop(lesson_id) for lesson_id in self.replaces]
        self.check_cap([*accepted.values(), self])
        for lesson in replaced:
            lesson.state = LessonState.RETIRED
        self.state = LessonState.ACCEPTED
        self.decided_by = decided_by.id
        self.decided_at = self.utc_now()
        await session.flush()
        return replaced

    async def decline(self, session: AsyncSession, *, decided_by: Account) -> None:
        """A proposal whose replaced lessons changed ends retired, so that a later review
        can propose its rule again."""
        accepted = await self._lock_accepted(session)
        self._check_proposed()
        self.decided_by = decided_by.id
        self.decided_at = self.utc_now()
        if all(lesson_id in accepted for lesson_id in self.replaces):
            self.state = LessonState.DECLINED
        else:
            self._retire(decided_by)
        await session.flush()
        logger.info("Lesson %s of agent %s is %s.", self.id, self.agent_id, self.state)

    async def send(self, session: AsyncSession) -> None:
        """Send the unsent proposal to the owner, or withdraw it when the owner has its rule."""
        await self._lock_accepted(session)
        self._check_unsent()
        lessons = await self._list_known(
            session, agent_id=self.agent_id, corrected_by=self.corrected_by
        )
        if self._get_same_rule([lesson for lesson in lessons if lesson.id != self.id], self.text):
            await self.withdraw(session, is_known=True)
        else:
            self.state = LessonState.PROPOSED
            await session.flush()
            logger.info("Lesson %s of agent %s is sent to the owner.", self.id, self.agent_id)

    async def withdraw(self, session: AsyncSession, *, is_known: bool = False) -> None:
        self._check_unsent()
        self.state = LessonState.WITHDRAWN
        self.decided_by = self.corrected_by
        self.decided_at = self.utc_now()
        await session.flush()
        withdrawn_by = "Druks: the owner has the rule" if is_known else "the person"
        logger.info(
            "Lesson %s of agent %s is withdrawn by %s.", self.id, self.agent_id, withdrawn_by
        )

    @staticmethod
    async def _list_known(
        session: AsyncSession, *, agent_id: str, corrected_by: str
    ) -> list["Lesson"]:
        """The lessons whose rule a proposal of ``corrected_by`` must not repeat."""
        return list(
            await session.scalars(
                select(Lesson)
                # A review holds the lessons that it read before its model call.
                .execution_options(populate_existing=True)
                .where(
                    Lesson.agent_id == agent_id,
                    or_(
                        Lesson.state.in_(
                            (
                                LessonState.PROPOSED,
                                LessonState.ACCEPTED,
                                LessonState.DECLINED,
                                LessonState.MOVED,
                            )
                        ),
                        # An unsent rule does not stop the same rule from another person.
                        and_(
                            Lesson.state.in_((LessonState.UNSENT, LessonState.WITHDRAWN)),
                            Lesson.corrected_by == corrected_by,
                        ),
                    ),
                )
            )
        )

    @staticmethod
    def _get_same_rule(lessons: Sequence["Lesson"], text: str) -> "Lesson | None":
        # A change of case or spacing does not make a rule new.
        return next(
            (
                lesson
                for lesson in lessons
                if lesson.text.casefold().split() == text.casefold().split()
            ),
            None,
        )

    def _check_unsent(self) -> None:
        if self.state != LessonState.UNSENT:
            raise ValidationError(
                f"The lesson is {self.state} already. Only the person who made the correction "
                "sends an unsent lesson to the owner, or keeps it back."
            )

    async def edit(self, session: AsyncSession, text: str, *, decided_by: Account) -> None:
        """Replace this accepted lesson with an accepted copy that holds ``text``."""
        await self._lock_accepted(session)
        if self.state != LessonState.ACCEPTED:
            raise ValidationError(
                f"The lesson is {self.state}. Edit an accepted lesson, or accept a proposal "
                "with your text."
            )
        if text == self.text:
            raise ValidationError("The text is the lesson's text already. Change the text first.")
        lesson = Lesson(
            agent_id=self.agent_id,
            text=text,
            replaces=[self.id],
            conversation_id=self.conversation_id,
            corrected_by=self.corrected_by,
            is_edited=True,
            outside_read=self.outside_read,
        )
        session.add(lesson)
        await session.flush()
        await lesson._accept(session, decided_by=decided_by)
        logger.info(
            "Lesson %s of agent %s is edited into lesson %s.", self.id, self.agent_id, lesson.id
        )

    async def retire(self, session: AsyncSession, *, retired_by: Account) -> None:
        await self._lock_accepted(session)
        if self.state != LessonState.ACCEPTED:
            raise ValidationError(f"The lesson is {self.state}. Only an accepted lesson retires.")
        self._retire(retired_by)
        await session.flush()
        logger.info(
            "Lesson %s of agent %s is retired by %s.", self.id, self.agent_id, retired_by.id
        )

    async def roll_back(self, session: AsyncSession, *, retired_by: Account) -> None:
        """Retire this lesson and restore the lessons that it replaced."""
        accepted = await self._lock_accepted(session)
        if self.state != LessonState.ACCEPTED:
            raise ValidationError(
                f"The lesson is {self.state}. Only an accepted lesson that replaced others "
                "rolls back."
            )
        if not self.replaces:
            raise ValidationError("The lesson replaced no lesson. Retire it instead.")
        replaced = list(
            await session.scalars(
                select(Lesson)
                .where(Lesson.id.in_(self.replaces))
                .execution_options(populate_existing=True)
            )
        )
        del accepted[self.id]
        self.check_cap([*accepted.values(), *replaced])
        for lesson in replaced:
            lesson.state = LessonState.ACCEPTED
        self._retire(retired_by)
        await session.flush()
        logger.info(
            "Lesson %s of agent %s is rolled back. It restores %d lessons.",
            self.id,
            self.agent_id,
            len(replaced),
        )

    async def move(self, session: AsyncSession, *, moved_by: Account) -> None:
        """Add the lesson's text to the end of the agent's instructions."""
        async with Agent.lock_with_folder(session, self.agent_id) as agent:
            await self._lock_accepted(session)
            if self.state != LessonState.ACCEPTED:
                raise ValidationError(
                    f"The lesson is {self.state}. Only an accepted lesson moves to the "
                    "instructions."
                )
            agent.instructions = "\n\n".join(filter(None, (agent.instructions.rstrip(), self.text)))
            await agent.write_file(session)
            self.state = LessonState.MOVED
            self.retired_by = moved_by.id
            self.retired_at = self.utc_now()
            await session.flush()
        logger.info(
            "Lesson %s of agent %s is moved to the instructions by %s.",
            self.id,
            self.agent_id,
            moved_by.id,
        )

    def _check_proposed(self) -> None:
        if self.state != LessonState.PROPOSED:
            raise ValidationError(
                f"The lesson is {self.state} already. Only a proposal is accepted or declined."
            )

    def _retire(self, retired_by: Account) -> None:
        self.state = LessonState.RETIRED
        self.retired_by = retired_by.id
        self.retired_at = self.utc_now()

    @staticmethod
    def check_cap(lessons: Sequence["Lesson"]) -> None:
        size = sum(len(lesson.text) for lesson in lessons)
        if size > LESSONS_CAP:
            raise ValidationError(
                f"The agent's accepted lessons would hold {size} characters, over the cap of "
                f"{LESSONS_CAP}. Replace or retire a lesson first."
            )

    async def _lock_accepted(self, session: AsyncSession) -> dict[str, "Lesson"]:
        """The agent's accepted lessons by id. The agent's row stays locked, so two decisions
        cannot both pass the cap."""
        if not await session.scalar(
            select(Agent.id).where(Agent.id == self.agent_id, Agent.is_active).with_for_update()
        ):
            raise ObjectNotFound("agent", {"id": self.agent_id})
        await session.refresh(self)
        return {
            lesson.id: lesson
            for lesson in await session.scalars(
                select(Lesson)
                .where(Lesson.agent_id == self.agent_id, Lesson.state == LessonState.ACCEPTED)
                .execution_options(populate_existing=True)
            )
        }
