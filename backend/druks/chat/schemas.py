from datetime import datetime
from typing import Annotated

from pydantic import (
    AliasPath,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    TypeAdapter,
    field_validator,
)

from druks.schemas import Schema
from druks.ui.blocks import Block, FileSummary, Stack
from druks.ui.fields import Field as FormField

from . import enums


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
    kind: enums.ConversationKind
    source: enums.ConversationSource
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


class TaskService(BaseModel):
    """A service that the first task of Set up Druks uses: its slug, whether the task needs
    it, and what the task does with it, in one line."""

    slug: Annotated[str, Field(description="The slug of a service of the installation.")]
    is_required: Annotated[
        bool, Field(description="True when the task cannot run without the service.")
    ]
    purpose: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=100),
        Field(description="One line that says what the task does with the service."),
    ]


class TaskSetting(BaseModel):
    """A setting of an app that the first task of Set up Druks reads: the app, the field
    of its settings, and the value that the person chose."""

    app: Annotated[str, Field(description="The name of the app, as its tool gives it.")]
    field: Annotated[str, Field(description="The name of a field of the app's settings.")]
    value: Annotated[
        bool | int | float | str,
        Field(description="The value to save, in the type of the field."),
    ]


# The services of one chat_connect call.
TASK_SERVICES = TypeAdapter(Annotated[list[TaskService], Field(min_length=1)])
# The settings of one chat_connect call.
TASK_SETTINGS = TypeAdapter(list[TaskSetting])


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
    role: enums.MessageRole
    body: str
    blocks: list[ReplyBlockResponse]
    shown_page: str | None
    reply_to: str | None
    state: enums.MessageState | None
    tool_calls: list[dict]
    # The harness that wrote the reply, or that ran the turn of the message. A reply that
    # Druks wrote itself has none.
    harness: str | None
    question: QuestionResponse | None
    # The lesson that the reply refers to.
    lesson_id: str | None
    is_internal: bool
    file: FileSummary | None
    transcript: str
    # The ids of the saved agent's lessons that the turn which answered the message read.
    lessons_used: list[str]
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
    cost_usd: float
    messages: list[MessageResponse]


class RunStatusResponse(Schema):
    # The status that a run reported, as its message shows it.
    id: str
    run: str
    # The app that declares the run's workflow, or None when no loaded app declares it.
    app: str | None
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
