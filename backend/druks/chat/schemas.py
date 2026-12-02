from datetime import datetime
from typing import TYPE_CHECKING, Annotated

from pydantic import AliasPath, BaseModel, ConfigDict, Field, StringConstraints, field_validator

from druks.schemas import Schema
from druks.ui.blocks import Block, FileSummary, Stack
from druks.ui.fields import Field as FormField

from .enums import ConversationSource, MessageRole, MessageState

if TYPE_CHECKING:
    from .models import Conversation


class AutomationResponse(Schema):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    is_accepted: bool


class ConversationResponse(Schema):
    model_config = ConfigDict(from_attributes=True)

    id: str
    title: str | None
    is_pinned: bool
    # Druks made the conversation for reports. Its person cannot write in it.
    is_internal: bool
    # Set up Druks, the conversation that Druks started for its person.
    is_onboarding: bool
    source: ConversationSource
    user_id: str | None
    user_name: str
    # The group or room of the conversation. Empty for a direct chat.
    thread_id: str
    created_at: datetime
    last_message_at: datetime
    message_count: int
    active_message_id: str | None
    agent_id: str | None
    agent_name: str | None = Field(default=None, validation_alias=AliasPath("agent", "name"))


class Choice(BaseModel):
    """A choice of the question that a chat's agent asks: a short label, and a description
    of one line when the label alone does not say what the choice means."""

    label: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=75),
        Field(description="A short label, as the person reads it."),
    ]
    description: Annotated[
        str,
        StringConstraints(strip_whitespace=True, max_length=100),
        Field(description="One line that says what the choice means."),
    ] = ""


class QuestionResponse(Schema):
    question: str
    choices: list[Choice]
    fields: list[FormField]


class ReplyBlockResponse(Schema):
    block: Block
    text_form: str


class MessageResponse(Schema):
    model_config = ConfigDict(from_attributes=True)

    id: str
    role: MessageRole
    body: str
    blocks: list[ReplyBlockResponse]
    shown_page: str | None
    reply_to: str | None
    state: MessageState | None
    tool_calls: list[dict]
    question: QuestionResponse | None
    is_internal: bool
    file: FileSummary | None
    transcript: str
    created_at: datetime
    delivered_at: datetime | None

    @field_validator("blocks", mode="before")
    @classmethod
    def add_text_forms(cls, blocks: list[dict] | None) -> list[dict]:
        """Each block that the reply shows, with its text form."""
        return [
            {"block": block, "text_form": block.to_markdown()}
            for block in Stack(blocks or []).blocks
        ]


class ConversationDetailResponse(ConversationResponse):
    deleted_at: datetime | None
    is_test: bool
    cost_usd: float
    messages: list[MessageResponse]

    @classmethod
    def from_conversation(cls, conversation: "Conversation") -> "ConversationDetailResponse":
        return cls(
            **ConversationResponse.model_validate(conversation).model_dump(),
            deleted_at=conversation.deleted_at,
            is_test=conversation.is_test,
            cost_usd=conversation.cost_usd,
            messages=[] if conversation.deleted_at else conversation.messages,
        )


class RunStatusResponse(Schema):
    # The status that a run reported, as its message shows it.
    id: str
    run: str
    # The app that declares the run's workflow. Empty when no loaded app declares it.
    app: str
    blocks: list[Block]
    # When the first run of the retry chain started. The status shows at that place.
    started_at: datetime


class ReminderResponse(Schema):
    model_config = ConfigDict(from_attributes=True)

    id: str
    conversation_id: str
    body: str
    cron: str
    next_send_at: datetime = Field(validation_alias="local_next_send_at")
