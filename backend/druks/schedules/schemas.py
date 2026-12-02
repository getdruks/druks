from datetime import datetime

from pydantic import ConfigDict

from druks.accounts.schemas import AccountResponse
from druks.schemas import Schema

from .models import Schedule


class ScheduleResponse(Schema):
    model_config = ConfigDict(from_attributes=True)

    id: str
    conversation_id: str
    tool: str
    arguments: dict
    cron: str
    next_run_at: datetime | None
    is_enabled: bool

    @classmethod
    def from_schedule(cls, schedule: Schedule, *, is_enabled: bool) -> "ScheduleResponse":
        return cls(
            id=schedule.id,
            conversation_id=schedule.conversation_id,
            tool=schedule.tool,
            arguments=schedule.arguments,
            cron=schedule.cron,
            next_run_at=schedule.next_run_at if is_enabled else None,
            is_enabled=is_enabled,
        )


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
    account_username: str
    tool: str
    instruction: str | None
    cron: str
    timezone: str
    next_run_at: datetime | None
    is_enabled: bool
    room: str | None
    source: str

    @classmethod
    def from_schedule(
        cls, schedule: Schedule, *, is_enabled: bool, room: str | None, instruction: str | None
    ) -> "AgentScheduleResponse":
        return cls(
            id=schedule.id,
            account_id=schedule.account_id,
            account_username=schedule.account.username,
            tool=schedule.tool,
            instruction=instruction,
            cron=schedule.cron,
            timezone=schedule.account.local_timezone,
            next_run_at=schedule.next_run_at if is_enabled else None,
            is_enabled=is_enabled,
            room=room,
            source=schedule.conversation.source,
        )
