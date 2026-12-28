from enum import StrEnum


class AgentKind(StrEnum):
    # The form of the agent editor, as Try it runs it. It stays out of every list of agents.
    DRAFT = "draft"
    PUBLISHED = "published"
