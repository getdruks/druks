# Workflows enqueue here; execution distributes across whichever processes
# launched DBOS. A workflow whose runs wait in line uses SUBJECT_RUN_QUEUE.
RUN_QUEUE = "druks"
TASK_QUEUE = "druks_tasks"
# The runs of a workflow whose runs on a subject wait in line. The queue runs one run of
# each workflow and subject at a time: its partition key is the workflow and the subject.
SUBJECT_RUN_QUEUE = "druks_subject_runs"
# A pause holds a chat for hours, so it has its own queue, apart from runs.
PAUSE_QUEUE = "druks_chat_pauses"
# Delivery retries on its own schedule, fully decoupled from run lifecycles.
NOTIFICATIONS_QUEUE = "druks_notifications"
# The failure a run records when a newer run replaces it.
REPLACED_FAILURE = "A newer run replaced this run."
# The failure a run records when Druks cancels it, still parked after its ask expired.
STALE_PARKED_FAILURE = "No worker ran this run after its ask expired."
# The failure a run records when Druks cancels it at start-up, because the file of its
# workflow changed or went away while the run went on.
FILE_CHANGED_FAILURE = (
    "The file of the workflow changed while the run went on, so the run cannot go on. "
    "Start the workflow again."
)
# The failure of a run whose replay met a step that the code of its workflow no longer
# has at that place: the code changed while the run went on.
STEP_CHANGED_FAILURE = (
    "The code of the workflow changed while the run went on. The run ran {recorded} where "
    "the code now runs {expected}. Retry runs the workflow again from that step."
)
# The workflow that records that failure. The run cannot: a step of its own can meet the
# same mismatch.
STEP_CHANGED_WORKFLOW = "run.record_step_change"
