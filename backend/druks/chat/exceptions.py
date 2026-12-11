from typing import ClassVar

from druks.exceptions import DruksError, PermissionDenied


class ChatError(DruksError):
    """Base for Chat service failures."""

    # Whether a delivery that raised it runs again.
    is_retryable: ClassVar[bool] = True


class ChatBridgeError(ChatError):
    """The bridge did not return a usable response."""


class ChatHarnessError(ChatError):
    """A person must change the Chat agent's settings or credentials."""

    is_retryable = False


class ChatAgentRefusedError(ChatHarnessError):
    """The conversation's agent no longer answers its person, so a retry cannot help."""


class ChatHarnessNotConnectedError(ChatHarnessError):
    """The Chat agent's provider is not connected."""


class ChatSandboxGone(ChatError):
    """The account has no live Chat sandbox."""


class ChatBridgeUnavailable(ChatBridgeError):
    """The loopback listener is not available."""


class ChannelHasNoThreadsError(ChatError):
    """The conversation's channel has no thread to read."""


class FileNotInThreadError(ChatError):
    """The file is not shared where the conversation's thread lives."""


class ChannelStartsNoConversationsError(ChatError):
    """The conversation's channel cannot start a chat with a person."""


class TranscriptionError(ChatError):
    """Druks got no transcript for a voice note."""


class ChatOutsideKeyError(PermissionDenied):
    """A key of one chat box named a chat of another box."""

    def __init__(self, conversation_id: str) -> None:
        super().__init__(
            f"Conversation {conversation_id} is outside this key's chats. The key acts "
            "only in the chats of its own agent, or only in the Bot's chats. Act in a chat of "
            "your own."
        )


class ReminderError(ChatError):
    """A reminder cannot be made as asked. The message says what to change."""


class FormError(ChatError):
    """The agent's fields make no form that the conversation can show. The message says
    what to change."""
