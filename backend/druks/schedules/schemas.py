from datetime import datetime

from pydantic import AliasPath, ConfigDict, Field

from druks.accounts.schemas import AccountResponse
from druks.schemas import Schema


class ScheduleResponse(Schema):
    model_config = ConfigDict(from_attributes=True)

    id: str
    conversation_id: str | None
    tool: str
    arguments: dict
    for_each: list[dict]
    cron: str


class ScheduleListResponse(ScheduleResponse):
    next_run_at: datetime | None
    is_enabled: bool


class AgentScheduleUsageResponse(Schema):
    model_config = ConfigDict(from_attributes=True)

    id: str
    tool: str
    cron: str
    account: AccountResponse


class AgentScheduleResponse(Schema):
    model_config = ConfigDict(from_attributes=True)

    id: str
    account_id: str
    account_username: str = Field(validation_alias=AliasPath("account", "username"))
    tool: str
    cron: str
    timezone: str = Field(validation_alias=AliasPath("account", "local_timezone"))
    channel: str | None = Field(validation_alias="channel_title")


class ToolField(Schema):
    name: str
    title: str
    type: str
    required: bool


class ScheduleResult(Schema):
    run_id: str | None
    conversation_id: str | None
    thread_url: str | None
    created_at: datetime
    state: str
    text: str | None


class ScheduleRunPage(Schema):
    runs: list[ScheduleResult]
    next_cursor: str | None


class AgentScheduleListResponse(AgentScheduleResponse):
    conversation_id: str | None
    arguments: dict | None
    for_each: list[dict]
    fields: list[ToolField]
    results: list[ScheduleResult | None]
    task: str | None
    next_run_at: datetime | None
    is_enabled: bool
    room: str | None
