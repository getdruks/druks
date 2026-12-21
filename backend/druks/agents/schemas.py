from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from druks.accounts.schemas import AccountResponse
from druks.durable.schemas import RunResponse
from druks.schedules.schemas import AgentScheduleUsageResponse
from druks.schemas import Schema
from druks.ui import FileSummary

NonBlank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class AgentDraft(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, from_attributes=True, populate_by_name=True
    )

    name: NonBlank
    description: str
    instructions: str
    skills: list[str]
    services: list[str]
    harness: str
    model: str
    is_private: bool = Field(alias="isPrivate")


class AgentRequest(BaseModel):
    name: NonBlank
    description: str
    instructions: str
    skills: list[str]
    services: list[str]
    harness: str
    model: str
    is_private: bool = Field(alias="isPrivate")
    channel_id: NonBlank | None = Field(default=None, alias="channelId")
    number_id: NonBlank | None = Field(default=None, alias="numberId")
    picture: NonBlank | None = None


class AgentUpdateRequest(AgentRequest):
    owner_id: str = Field(alias="ownerId")
    channel_id: NonBlank | None = Field(alias="channelId")
    number_id: NonBlank | None = Field(alias="numberId")
    picture: NonBlank | None


class AgentPreviewRequest(AgentDraft):
    name: str
    owner_id: str = Field(alias="ownerId")


class AgentResponse(Schema):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    slug: str
    description: str
    instructions: str
    skills: list[str]
    services: list[str]
    harness: str
    model: str
    owner_id: str
    is_private: bool
    channel_id: str | None
    number_id: str | None
    picture: FileSummary | None


class AgentBillingResponse(Schema):
    model_config = ConfigDict(from_attributes=True)

    method: str
    provider_label: str
    account: AccountResponse | None


class AgentActivityResponse(Schema):
    model_config = ConfigDict(from_attributes=True)

    runs: int
    cost_usd: float
    people: int
    last_ask_at: datetime | None


class AgentWorkflowResponse(Schema):
    kind: str
    # The ``agent`` of the file of the workflow: the slug of the agent, or the read of
    # the input or the field that named the agent.
    agent: str


class AgentListResponse(AgentResponse):
    owner: AccountResponse
    model_label: str
    activity: AgentActivityResponse
    billing: AgentBillingResponse | None
    channel_name: str | None
    number: str | None
    # Each workflow that works as the agent, among those that the reader can use: its
    # file names the agent, or it read the agent from a value.
    workflows: list[AgentWorkflowResponse]


class AgentConversationResponse(Schema):
    model_config = ConfigDict(from_attributes=True)

    account: AccountResponse


class AgentRunUsageResponse(Schema):
    model_config = ConfigDict(from_attributes=True)

    running: int
    waiting: int
    waiting_for_you: int


class AgentUsageResponse(Schema):
    model_config = ConfigDict(from_attributes=True)

    runs: AgentRunUsageResponse
    conversations: list[AgentConversationResponse]
    schedules: list[AgentScheduleUsageResponse]
    channel_id: str | None
    channel_name: str | None


class AgentRunResponse(RunResponse):
    # The task in words of a run that chat_run_task started.
    task: str | None
    channel: str | None
    room: str | None
    schedule_id: str | None
    schedule_cron: str | None


class AgentChatResponse(Schema):
    id: str
    title: str | None
    channel: str | None
    last_message_at: datetime
    is_current: bool
    reply: str | None


class AgentServiceResponse(Schema):
    # A service or MCP server that an agent can list, with the reader's own sign-in.
    name: str
    title: str
    credential: str
    connected: bool
    profile: dict[str, object]


class AgentChannelResponse(Schema):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    agent_id: str | None
    agent_name: str | None


class OutsideReadResponse(Schema):
    # The MCP server of the call. None for a web tool of the harness.
    server: str | None
    tool: str
    title: str
    input: object


class LessonResponse(Schema):
    id: str
    text: str
    state: str
    # The accepted lessons that the lesson replaces.
    replaces: list[str]
    # Null when the reader cannot open the conversation.
    conversation_id: str | None
    corrected_by: AccountResponse
    decided_by: AccountResponse | None
    decided_at: datetime | None
    retired_by: AccountResponse | None
    retired_at: datetime | None
    is_edited: bool
    is_flagged: bool
    # What the conversation of a flagged lesson read. Null when the reader can neither
    # edit the agent nor open the conversation.
    outside_read: OutsideReadResponse | None
