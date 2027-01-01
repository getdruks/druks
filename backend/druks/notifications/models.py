import copy
import secrets
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    CheckConstraint,
    ColumnElement,
    ForeignKey,
    Index,
    Select,
    String,
    and_,
    case,
    or_,
    select,
    text,
    tuple_,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql.selectable import ScalarSelect

from druks import ui
from druks.accounts.models import Account
from druks.core.models import Uuid7Pk
from druks.models import Base
from druks.notifications import constants
from druks.notifications.datastructures import LoginNoticeReason, NotificationState
from druks.notifications.exceptions import InvalidChoiceError
from druks.ui.blocks import iter_parts

if TYPE_CHECKING:
    from sqlalchemy import Row

    from druks.durable.models import Run


def mint_correlation_token() -> str:
    # A URL-safe token of 256 bits. It is the default of Notification.correlation_token.
    # Every row thus gets one at flush.
    return secrets.token_urlsafe(32)


class Notification(Base, Uuid7Pk):
    __tablename__ = "notifications"
    __table_args__ = (
        CheckConstraint(
            "num_nonnulls(conversation_id, account_id) = 1",
            name="notifications_one_target_check",
        ),
        Index("notifications_account_idx", "account_id", "created_at"),
        Index(
            "notifications_conversation_idx",
            "conversation_id",
            postgresql_where=text("conversation_id IS NOT NULL"),
        ),
        # A run has one status, which each of its reports replaces.
        Index(
            "notifications_run_status_idx",
            "run_id",
            unique=True,
            postgresql_where=text(f"reason = '{constants.STATUS_REASON}'"),
        ),
    )

    # The subject ({type, id}) of the run that the notification is about. None when that
    # run has no subject, or when the notification is about no run.
    subject: Mapped[dict | None] = mapped_column(JSONB, default=None)
    # Why it fired: a machine category, such as "gate.parked".
    reason: Mapped[str]
    # Markdown that the caller writes. It is never a template.
    body: Mapped[str]
    # The Druks blocks whose text form is the body, as JSON. A channel that draws blocks
    # draws these. A channel that draws none sends the body. None for a body of text.
    blocks: Mapped[list[dict] | None] = mapped_column(JSONB, default=None)
    # Where a chat agent's question starts in the body, after its reply.
    question_offset: Mapped[int | None] = mapped_column(default=None)
    # The offered choices [{id, label}]. None for a one-way notification.
    actions: Mapped[list[dict] | None] = mapped_column(JSONB, default=None)
    # The druks.ui fields of a chat agent's form, or of a parked run's questions and note.
    fields: Mapped[list[dict] | None] = mapped_column(JSONB, default=None)
    # The parked run that a reply goes to. (run_id, run_parked_at) is the exact round that
    # a click answers. The row stores it, because a run can park again on a new round
    # before the person acts.
    run_id: Mapped[str | None] = mapped_column(
        ForeignKey("durable_runs.id", ondelete="SET NULL"), default=None
    )
    run_parked_at: Mapped[datetime | None] = mapped_column(default=None)
    # The end that the run of a status announced in its last step. DBOS records that end
    # only after the step. A send that comes first thus reads it here.
    run_end: Mapped[str | None] = mapped_column(default=None)
    # A human view-link. The buttons carry the respond capability. This link never does.
    deep_link: Mapped[str | None] = mapped_column(default=None)
    # The login that a notice asks a person to act on: a subscription or a browser profile.
    subscription_id: Mapped[str | None] = mapped_column(ForeignKey("vault.id", ondelete="RESTRICT"))
    profile_id: Mapped[str | None] = mapped_column(
        ForeignKey("browser_profiles.id", ondelete="RESTRICT")
    )
    # The account that ended the cause of the notice, and when.
    resolved_by: Mapped[str | None] = mapped_column(ForeignKey("accounts.id", ondelete="RESTRICT"))
    resolved_at: Mapped[datetime | None]
    # The chat that shows the buttons: a question of its agent, or a run that it started.
    conversation_id: Mapped[str | None] = mapped_column(
        ForeignKey("chat_conversations.id", ondelete="CASCADE"), default=None
    )
    # The account that the notification is for. Only that account reads it in Druks.
    account_id: Mapped[str | None] = mapped_column(
        ForeignKey("accounts.id", ondelete="RESTRICT"), default=None
    )
    # The handle that lets a click answer the notification. The default mints it at flush.
    correlation_token: Mapped[str] = mapped_column(
        String, unique=True, default=mint_correlation_token
    )
    state: Mapped[str] = mapped_column(default=NotificationState.PENDING.value)
    # The posted message's id, as the service that posted it names it.
    message_id: Mapped[str | None] = mapped_column(default=None)
    # How many times deliver() ran for this row, across outbox retries.
    attempts: Mapped[int] = mapped_column(default=0)
    # Druks stores only a sanitized error. API responses show it.
    last_error: Mapped[str | None] = mapped_column(default=None)
    delivered_at: Mapped[datetime | None] = mapped_column(default=None)
    # When the person marked the notification read.
    read_at: Mapped[datetime | None] = mapped_column(default=None)
    created_at: Mapped[datetime] = mapped_column(default=Base.utc_now)
    updated_at: Mapped[datetime] = mapped_column(default=Base.utc_now)

    @classmethod
    async def create(
        cls,
        session: AsyncSession,
        *,
        conversation_id: str | None = None,
        account_id: str | None = None,
        reason: str,
        body: str,
        blocks: list[dict] | None = None,
        question_offset: int | None = None,
        subject: dict | None = None,
        actions: list[dict] | None = None,
        fields: list[dict] | None = None,
        run_id: str | None = None,
        run_parked_at: datetime | None = None,
        deep_link: str | None = None,
        subscription_id: str | None = None,
        profile_id: str | None = None,
    ) -> "Notification":
        # The create seam. It persists the row and enqueues nothing. The column default
        # mints the token. A workflow step can then call it. The body enqueues the outbox
        # afterwards.
        notification = cls(
            conversation_id=conversation_id,
            account_id=account_id,
            reason=reason,
            body=body,
            blocks=blocks,
            question_offset=question_offset,
            subject=subject,
            actions=actions,
            fields=fields,
            run_id=run_id,
            run_parked_at=run_parked_at,
            deep_link=deep_link,
            subscription_id=subscription_id,
            profile_id=profile_id,
        )
        session.add(notification)
        await session.flush()
        return notification

    @classmethod
    def get_unread_id(cls, account: Account, *conditions: ColumnElement[bool]) -> ScalarSelect:
        """Only the latest notice for an item can give it a dot."""
        return (
            select(case((cls.read_at.is_(None), cls.id)))
            .where(cls.account_id == account.id, *conditions)
            .order_by(cls.created_at.desc(), cls.id.desc())
            .limit(1)
            .scalar_subquery()
        )

    @classmethod
    def is_login_notice_for(cls, account: Account) -> ColumnElement[bool]:
        return and_(
            cls.account_id == account.id,
            cls.reason.in_(list(LoginNoticeReason)),
            # A notice from before Druks kept the login names no login.
            or_(cls.subscription_id.is_not(None), cls.profile_id.is_not(None)),
        )

    @classmethod
    def select_open_notices(cls, account: Account) -> Select:
        """The notices that ask ``account`` to act on a login whose cause is still there."""
        return select(cls).where(cls.is_login_notice_for(account), cls.resolved_at.is_(None))

    @classmethod
    def select_resolved_notices(
        cls, account: Account, *, before: tuple[datetime, str] | None, limit: int
    ) -> Select:
        """The newest ``limit`` notices of ``account`` about a login that a person signed in
        to again, with that person. A notice of a deleted login names no person, so
        it is left out."""
        statement = (
            select(
                cls.id,
                cls.created_at.label("asked_at"),
                cls.reason,
                cls.body,
                cls.profile_id,
                cls.resolved_at.label("done_at"),
                Account.username,
            )
            .join(Account, Account.id == cls.resolved_by)
            .where(cls.is_login_notice_for(account), cls.resolved_at.is_not(None))
        )

        if before:
            statement = statement.where(tuple_(cls.resolved_at, cls.id) < before)
        return statement.order_by(cls.resolved_at.desc(), cls.id.desc()).limit(limit)

    @classmethod
    async def resolve_notices(
        cls,
        session: AsyncSession,
        *,
        account: Account | None,
        subscription_id: str | None = None,
        profile_id: str | None = None,
    ) -> None:
        """Resolve the open notices about one subscription or one browser profile, for each
        person who got one. ``account`` is the person who signed in again. With no
        ``account``, nobody did: the login is deleted or has a newer notice."""
        now = cls.utc_now()
        await session.execute(
            update(cls)
            .where(
                cls.subscription_id == subscription_id,
                cls.profile_id == profile_id,
                cls.resolved_at.is_(None),
            )
            .values(resolved_by=account.id if account else None, resolved_at=now, updated_at=now)
        )

    def mark_read(self) -> None:
        """A notification that is read keeps the time of its first read."""
        if not self.read_at:
            self.read_at = self.updated_at = self.utc_now()

    @classmethod
    def select_unread_results(cls, account: Account) -> Select:
        """Each notice that tells ``account`` of a result in a chat that the person has not
        opened since, with the run."""
        # These modules load the notifications.
        from druks.chat.models import Conversation  # noqa: PLC0415
        from druks.durable.models import Run  # noqa: PLC0415

        return (
            select(cls.id, cls.created_at, Run)
            .join(Run, Run.id == cls.run_id)
            .join(Conversation, Conversation.id == Run.conversation_id)
            .where(
                cls.account_id == account.id,
                cls.reason == constants.RUN_FINISHED_REASON,
                cls.read_at.is_(None),
                Conversation.is_active,
            )
        )

    @classmethod
    async def mark_results_read(
        cls, session: AsyncSession, account: Account, conversation_id: str
    ) -> None:
        """Mark as read each notice that tells ``account`` of a result in the chat. The
        person opened that chat."""
        # druks.durable loads the chat models, which import this module.
        from druks.durable.models import Run  # noqa: PLC0415

        now = cls.utc_now()
        await session.execute(
            update(cls)
            .where(
                cls.account_id == account.id,
                cls.reason == constants.RUN_FINISHED_REASON,
                cls.read_at.is_(None),
                cls.run_id.in_(select(Run.id).where(Run.conversation_id == conversation_id)),
            )
            .values(read_at=now, updated_at=now)
        )

    @classmethod
    async def get_status(cls, session: AsyncSession, run_id: str) -> "Notification | None":
        """The status that the run reported, or that a run which it retries reported. None
        when neither reported one."""
        # druks.durable loads the chat models, which import this module.
        from druks.durable.dbos_state import retry_chain  # noqa: PLC0415

        return await session.scalar(
            select(cls).where(
                cls.run_id.in_(retry_chain(run_id)), cls.reason == constants.STATUS_REASON
            )
        )

    @classmethod
    async def list_statuses(
        cls, session: AsyncSession, conversation_id: str
    ) -> "list[Row[Notification, Run]]":
        """The status of each run that the conversation started, with the run that has it
        now. The list holds the status of a run that ended, and a status whose delivery
        failed."""
        # druks.durable loads the chat models, which import this module.
        from druks.durable.models import Run  # noqa: PLC0415

        rows = await session.execute(
            select(cls, Run)
            .join(Run, Run.id == cls.run_id)
            .where(cls.conversation_id == conversation_id, cls.reason == constants.STATUS_REASON)
            # uuid7 ids are time-ordered. The oldest status thus comes first.
            .order_by(cls.id)
        )
        return list(rows.all())

    @classmethod
    async def get_for_token(cls, session: AsyncSession, token: str) -> "Notification | None":
        return (
            await session.execute(select(cls).where(cls.correlation_token == token))
        ).scalar_one_or_none()

    @classmethod
    async def list_open(
        cls, session: AsyncSession, run_id: str, parked_at: datetime
    ) -> list["Notification"]:
        """The posted messages that still show buttons for the question that the run
        parked on at ``parked_at``."""
        statement = select(cls).where(
            cls.run_id == run_id,
            cls.run_parked_at == parked_at,
            cls.state == NotificationState.DELIVERED.value,
            cls.message_id.is_not(None),
            # A message without buttons stores JSON null, which is not SQL NULL.
            cls.actions != JSONB.NULL,
        )
        return list(await session.scalars(statement))

    @classmethod
    async def list_unanswered(
        cls, session: AsyncSession, run_id: str, parked_at: datetime
    ) -> list["Notification"]:
        """The messages that ask the question that the run parked on at ``parked_at``, posted
        or still in the queue, and that nobody answered."""
        statement = select(cls).where(
            cls.run_id == run_id,
            cls.run_parked_at == parked_at,
            cls.state != NotificationState.ACKNOWLEDGED.value,
        )
        return list(await session.scalars(statement))

    @classmethod
    async def list_open_questions(
        cls, session: AsyncSession, conversation_id: str
    ) -> list["Notification"]:
        """The questions of the conversation's agent that no answer closed yet, posted or
        still in the queue. A notification of the conversation with no run is its agent's
        question."""
        statement = select(cls).where(
            cls.conversation_id == conversation_id,
            cls.run_id.is_(None),
            cls.state != NotificationState.ACKNOWLEDGED.value,
        )
        return list(await session.scalars(statement))

    @property
    def is_acknowledged(self) -> bool:
        return self.state == NotificationState.ACKNOWLEDGED

    async def get_account(self, session: AsyncSession) -> Account:
        """The account that the notification is for: its own, or the account of its
        conversation. The outbox sends a notification that it read in another session, so
        the read goes through ``session``."""
        # The chat models import this module. Thus this import cannot be at the top.
        from druks.chat.models import Conversation  # noqa: PLC0415

        if self.conversation_id:
            conversation = await session.get(Conversation, self.conversation_id)
            return await session.get(Account, conversation.account_id)
        return await session.get(Account, self.account_id)

    async def get_posted_status(self, session: AsyncSession) -> "Notification | None":
        """The status of the run that asks this question, when the reader of the question has
        its message. None for a notification that asks no question of a run."""
        if self.run_parked_at:
            status = await self.get_status(session, self.run_id)
            if status and status.message_id and status.account_id == self.account_id:
                return status

    def get_action(self, action_id: str) -> dict:
        """The offered choice that a click on ``action_id`` picks."""
        for action in self.actions:
            if action["id"] == action_id:
                return action
        raise InvalidChoiceError(
            f"This question offers no choice {action_id!r}. Answer with a choice that it offers."
        )

    def get_action_at(self, position: list[int]) -> dict:
        """The action at ``position`` in the blocks. The position is the index of a block. A
        form adds the number of one of its actions. Number 0 is the form's own action, and its
        extra actions follow. A table adds the row and the cell. Raises InvalidChoiceError when
        a line of text replaced the action, because the action ran."""
        match position, self.blocks[position[0]]:
            case [_], {"block": "action"} as action:
                return action
            case [_, number], {"block": "form", "action": action, "extraActions": extra_actions}:
                return [action, *extra_actions][number]
            case [_, row, cell], {"block": "table", "rows": rows}:
                match rows[row]["cells"][cell]:
                    case {"value": "controls", "controls": [{"block": "action"} as action]}:
                        return action
        raise InvalidChoiceError(constants.ACTION_GONE_MESSAGE)

    def list_fields_at(self, position: list[int]) -> list[dict]:
        """The fields that the action at ``position`` sends: the inputs of its form, or its
        own when it is alone or in a cell of a table. Raises as ``get_action_at`` does."""
        action = self.get_action_at(position)
        match position:
            case [index, _]:
                fields = ui.Form.model_validate(self.blocks[index]).inputs
            case _:
                fields = ui.Action.model_validate(action).fields
        return [field.model_dump() for field in fields]

    async def get_inputs(
        self, session: AsyncSession, *, question: str | None = None
    ) -> tuple[list[dict] | None, list[dict] | None]:
        """The inputs and the buttons of the message. The message of an ``ask`` step shows
        one question: the field named ``question``, or else the first, with the answer that
        Back or Next kept. Back shows the question before it, and Next the question after
        it. The last question has every button in place of Next, the texts that the person
        can edit and the note input. Stop is on each question, so that a person can stop at any
        of them. Each other message shows every input and every button."""
        # The workflows import this module. Thus these imports cannot be at the top.
        from druks.durable.models import Run  # noqa: PLC0415
        from druks.workflows import AskReply  # noqa: PLC0415

        run = self.run_id and await session.get(Run, self.run_id)
        if not (run and run.input_gate == AskReply.name and self.fields):
            return self.fields, self.actions
        names = [
            field["name"]
            for field in self.fields
            if field["name"].startswith(constants.QUESTION_FIELD_PREFIX)
        ]
        index = names.index(question) if question else 0
        actions = []
        if index:
            actions.append({"id": names[index - 1], "label": constants.BACK_LABEL})
        if index < len(names) - 1:
            actions.append({"id": names[index + 1], "label": constants.NEXT_LABEL})
            actions += [action for action in self.actions if action["id"] == "stop"]
            return [self.fields[index]], actions
        return self.fields[index:], actions + self.actions

    def get_values(self, values: dict) -> dict:
        """``values``, the answers in the inputs of a click, over the answers that the
        message keeps. Back and Next keep the answer of each question that the message no
        longer shows."""
        kept = {field["name"]: field["value"] for field in self.fields or [] if field.get("value")}
        return {**kept, **values}

    async def keep_answers(self, values: dict) -> None:
        """Keep ``values``, the answers in the inputs of a click on Back or Next, as the
        values of their fields. The message shows each again with its question. The run
        sees none of them until a control answers it."""
        # The change goes on a copy, because SQLAlchemy sees no change inside the loaded JSON.
        fields = copy.deepcopy(self.fields)
        for field in fields:
            if field["name"] in values:
                field["value"] = values[field["name"]]
        self.fields = fields
        self.updated_at = Base.utc_now()
        await self.session.flush()

    async def replace(self, stack: ui.Stack, *, run: "Run") -> None:
        """Make ``stack`` the report of the status. ``run`` is the run that reports: the run
        of the status, or a run that retries it and becomes the run of the status."""
        self.blocks = [block.model_dump(mode="json", by_alias=True) for block in stack.blocks]
        self.body = stack.to_markdown()
        self.run_id = run.id
        self.deep_link = run.get_link()
        # A run that reports has no end yet.
        self.run_end = None
        self.updated_at = Base.utc_now()
        await self.session.flush()

    async def follow(self, run: "Run", *, state: str) -> None:
        """Follow ``run``: the run of the status, or a run that retries it and becomes the
        run of the status. ``state`` is the state that the run announced. The status keeps
        it when it is an end."""
        self.run_id = run.id
        self.deep_link = run.get_link()
        self.run_end = state if state in constants.RUN_ENDS else None
        self.updated_at = Base.utc_now()
        await self.session.flush()

    async def draw(self, run: "Run") -> ui.Stack:
        """The status as its message shows it: the report and, while ``run`` waits or after
        it ends, where the run stands. Then each step that the report shows in progress
        gets that state. A callout at the end says it."""
        stack = ui.Stack(self.blocks)
        state = self.run_end or run.state
        if state in constants.RUN_STATE_CALLOUTS:
            message, tone = constants.RUN_STATE_CALLOUTS[state]
            if run.input_request:
                message = constants.ASK_CALLOUT.format(label=(await run.get_ask())["label"])
            label, step_tone = constants.RUN_STATE_STEPS[state]
            for step in iter_parts(stack.blocks, ui.ProgressStep):
                if step.status.tone == "active":
                    step.status = step.status.model_copy(update={"label": label, "tone": step_tone})
            stack.blocks.append(ui.Callout(message, tone=tone))
        return stack

    async def add_app_change(self) -> bool:
        """Put the line that the app changed before the question, and say whether this call
        did. A click and the edit of the message can both add it, so the row is locked."""
        await self.session.refresh(self, with_for_update=True)
        if self.body.startswith(constants.APP_CHANGED_MESSAGE):
            return False
        line = ui.Markdown(constants.APP_CHANGED_MESSAGE)
        if self.blocks:
            # The line joins the first block, so that each action keeps its position.
            head = ui.Stack([line, self.blocks[0]]).model_dump(mode="json", by_alias=True)
            self.blocks = [head, *self.blocks[1:]]
        self.body = f"{line.text}\n\n{self.body}"
        self.updated_at = Base.utc_now()
        await self.session.flush()
        return True

    async def mark_action_run(self, position: list[int], *, username: str) -> None:
        """Replace the action at ``position`` with the line that says ``username`` ran it.
        Then write the body again. For a form, the line replaces the whole form. In a table,
        the line replaces the cell. A later click on an action of that block or cell then
        runs nothing."""
        line = constants.ACTION_RUN_MESSAGE.format(
            username=username, label=self.get_action_at(position)["label"]
        )
        # The change goes on a copy, because SQLAlchemy sees no change inside the loaded JSON.
        blocks = copy.deepcopy(self.blocks)
        match position:
            case [index] | [index, _]:
                blocks[index] = ui.Text(line).model_dump(mode="json", by_alias=True)
            case [index, row, cell]:
                cells = blocks[index]["rows"][row]["cells"]
                cells[cell] = ui.TextValue(line).model_dump(mode="json", by_alias=True)
        self.blocks = blocks
        self.body = ui.Stack(blocks).to_markdown()
        self.updated_at = Base.utc_now()
        await self.session.flush()

    async def mark_delivered(self, message_id: str | None = None) -> None:
        """Record the posted message. A notification that a claim acknowledged during the
        post stays acknowledged."""
        await self.session.execute(
            update(Notification)
            .where(Notification.id == self.id)
            .values(
                message_id=message_id,
                state=case(
                    (
                        Notification.state == NotificationState.ACKNOWLEDGED.value,
                        Notification.state,
                    ),
                    else_=NotificationState.DELIVERED.value,
                ),
                # Druks sends a status again after a send that failed. A send that succeeds
                # clears that error.
                last_error=None,
                delivered_at=Base.utc_now(),
                updated_at=Base.utc_now(),
            )
        )
        await self.session.refresh(self)

    async def mark_failed(self, reason: str) -> None:
        self.state = NotificationState.FAILED.value
        self.last_error = reason
        self.updated_at = Base.utc_now()
        await self.session.flush()

    async def mark_acknowledged(self) -> bool:
        # An atomic claim. Exactly one concurrent responder makes the transition. DBOS already
        # deduplicated the send of the other responder by the round key.
        claimed = await self.session.execute(
            update(Notification)
            .where(
                Notification.id == self.id,
                Notification.state != NotificationState.ACKNOWLEDGED.value,
            )
            .values(state=NotificationState.ACKNOWLEDGED.value, updated_at=Base.utc_now())
        )
        await self.session.refresh(self)
        return claimed.rowcount == 1
