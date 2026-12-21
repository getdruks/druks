# One sync or removal of a collection runs at a time, under this lock and the collection's id.
COLLECTION_LOCK_PREFIX = "skills:collection:"
# A sync that a push queues starts when no push came for this time, and at the latest after
# the limit, so that a burst of pushes costs one download.
SYNC_DELAY_SECONDS = 5
SYNC_DELAY_LIMIT_SECONDS = 60

SYNC_FAILED_REASON = "skills.sync_failed"
SYNC_FAILED_NOTIFICATION = (
    "A push to {repo} did not update its skills, so they stay as they were. {reason}"
)
# The admins get one notification for a collection in this time, however many pushes fail.
SYNC_FAILED_NOTIFICATION_KEY_PREFIX = "skills:sync_failed:"
SYNC_FAILED_NOTIFICATION_SECONDS = 24 * 60 * 60
