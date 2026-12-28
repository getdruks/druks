from datetime import datetime

from druks.accounts.schemas import AccountResponse
from druks.schemas import Schema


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
    # Null when the reader can neither edit the agent nor open the conversation.
    outside_read: OutsideReadResponse | None
