from druks.chat.enums import ConversationSource

# The event of a run that keeps the id of the agent that the run worked as.
AGENT_EVENT = "agent"
PRIVATE_AGENT_MESSAGE = "Only the agent's owner, {owner}, can talk to a private agent."

# A channel shows only these types as a reply's icon.
PICTURE_CONTENT_TYPES = ("image/png", "image/jpeg", "image/gif")

# The source of each channel that an Agent file can name.
FILE_CHANNEL_SOURCES = {
    "phone": ConversationSource.CALL,
    "whatsapp": ConversationSource.WHATSAPP,
    "slack": ConversationSource.SLACK,
}
