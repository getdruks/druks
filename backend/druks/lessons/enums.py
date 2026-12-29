from enum import StrEnum


class LessonState(StrEnum):
    # The person who made the correction has not sent it for review.
    UNSENT = "unsent"
    # The person kept it back, or the rule already existed.
    WITHDRAWN = "withdrawn"
    PROPOSED = "proposed"
    ACCEPTED = "accepted"
    DECLINED = "declined"
    # Also a replaced lesson, a rolled-back one, and a declined out-of-date proposal.
    RETIRED = "retired"
    MOVED = "moved"
