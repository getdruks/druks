from enum import StrEnum


class LessonState(StrEnum):
    # Another person's proposal, not sent to the owner yet.
    UNSENT = "unsent"
    # The person kept it back, or the owner had the same rule at the send.
    WITHDRAWN = "withdrawn"
    PROPOSED = "proposed"
    ACCEPTED = "accepted"
    DECLINED = "declined"
    # Also a replaced lesson, a rolled-back one, and a declined out-of-date proposal.
    RETIRED = "retired"
    MOVED = "moved"
