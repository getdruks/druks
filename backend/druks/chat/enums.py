from enum import StrEnum


class BotAccess(StrEnum):
    """Who a Bot's number answers and which account owns each conversation."""

    # Anyone writes under the number's bot account. The number has an admin.
    PUBLIC = "public"
    # Only operators who paired their phone write, each under their own account. There
    # is no admin.
    PRIVATE = "private"


class ConversationSource(StrEnum):
    WEB = "web"
    WHATSAPP = "whatsapp"
    SLACK = "slack"
    MSTEAMS = "msteams"
    GITHUB = "github"
    CALL = "call"
    MCP = "mcp"


class ConversationKind(StrEnum):
    DEFAULT = "default"
    # Druks made it for a workflow that no chat started, or for one run that a schedule
    # starts for a room. The agent tells the result there, and its person answers.
    WORKFLOW = "workflow"
    # Druks made it for a schedule's reports, at the top of a room. Its person reads it and
    # cannot write in it.
    SCHEDULE = "schedule"
    # Set up Druks, the conversation that Druks starts for a new operator. The kind marks
    # it, not its title: another conversation can have the same title.
    ONBOARDING = "onboarding"
    # Try it in the agent editor: a chat with the unsaved draft. It stays out of Chat.
    PREVIEW = "preview"


class MessageRole(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"


class MessageState(StrEnum):
    """Where the person's message is in its turn. Replies carry no state."""

    PENDING = "pending"
    # It waits for the next turn that a pending message starts.
    DEFERRED = "deferred"
    DELIVERED = "delivered"
    REPLIED = "replied"
    INTERRUPTED = "interrupted"
    CANCELLED = "cancelled"
    FAILED = "failed"


class PauseSignal(StrEnum):
    """What Druks sends to a chat's open pause. With no signal, the pause ends when
    the phone stays quiet for long enough."""

    # The phone sent another message in the chat: the quiet time starts again.
    EXTEND = "extend"
    # The admin resumed the chat: the pause ends now.
    RESUME = "resume"
