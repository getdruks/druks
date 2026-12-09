from druks.chat.channels.base import Channel
from druks.chat.enums import ConversationSource

from .services import Mcp


class McpChannel(Channel):
    name = ConversationSource.MCP
    service = Mcp
    has_turns = False
