# The event of a run that keeps the id of the agent that the run worked as.
AGENT_EVENT = "agent"
PRIVATE_AGENT_MESSAGE = "Only the agent's owner, {owner}, can talk to a private agent."

# A channel shows only these types as a reply's icon.
PICTURE_CONTENT_TYPES = ("image/png", "image/jpeg", "image/gif")

# The accepted lessons of one agent hold at most this many characters. Every call of the
# agent reads them, so they stay short.
LESSONS_CAP = 2000
