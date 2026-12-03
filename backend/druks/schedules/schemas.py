from datetime import datetime

from pydantic import AliasPath, ConfigDict, Field

from druks.accounts.schemas import AccountResponse
from druks.schemas import Schema


class ScheduleResponse(Schema):
    model_config = ConfigDict(from_attributes=True)

    id: str
    conversation_id: str
    tool: str
    arguments: dict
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
    source: str = Field(validation_alias=AliasPath("conversation", "source"))


class AgentScheduleListResponse(AgentScheduleResponse):
    instruction: str | None
    next_run_at: datetime | None
    is_enabled: bool
    room: str | None
