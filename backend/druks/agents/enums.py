from enum import StrEnum


class AgentKind(StrEnum):
    # The form of the agent editor, as Try it runs it. It stays out of every list of agents.
    DRAFT = "draft"
    PUBLISHED = "published"


class LessonState(StrEnum):
    # Another person's correction proposed it, and that person has not sent it to the owner
    # yet. The agent's page does not show it, and only that person's chat asks about it.
    UNSENT = "unsent"
    # The person who made the correction kept it back from the owner, or Druks withdrew it
    # at the send because the owner had the same rule already. It never reaches the owner,
    # and it ends there.
    WITHDRAWN = "withdrawn"
    # The owner has not decided yet.
    PROPOSED = "proposed"
    # The agent reads it in every call.
    ACCEPTED = "accepted"
    DECLINED = "declined"
    # The owner or an admin retired it, a lesson that replaced it took it out, or a rollback
    # undid its acceptance. A rollback of the lesson that replaced it restores it.
    RETIRED = "retired"
    # Its text is part of the agent's instructions now.
    MOVED = "moved"
