# Workflows enqueue here; execution distributes across whichever processes
# launched DBOS. A workflow whose runs wait in line uses SUBJECT_RUN_QUEUE.
RUN_QUEUE = "druks"
TASK_QUEUE = "druks_tasks"
# The runs of a workflow whose runs on a subject wait in line. The queue runs one run of
# each workflow and subject at a time: its partition key is the workflow and the subject.
SUBJECT_RUN_QUEUE = "druks_subject_runs"
# The task that cancels the older waiting runs of a workflow and a subject, after a start.
REPLACE_WAITING_WORKFLOW = "druks.replace_waiting"
# A pause holds a chat for hours, so it has its own queue, apart from runs.
PAUSE_QUEUE = "druks_chat_pauses"
# Delivery retries on its own schedule, fully decoupled from run lifecycles.
NOTIFICATIONS_QUEUE = "druks_notifications"
# The failure a run records when a newer run replaces it.
REPLACED_FAILURE = "A newer run replaced this run."
# The failure a run records when Druks cancels it, still parked after its ask expired.
STALE_PARKED_FAILURE = "No worker ran this run after its ask expired."
# The failure a run records when its replay meets a step that the run did not record there.
STEP_MISMATCH_FAILURE = (
    "The run did the step '{recorded}'. The workflow now has the step '{expected}' there, "
    "so the run cannot go on. Start the workflow again."
)
# The failure a run records when its workflow no longer takes the input of the run.
INPUT_MISMATCH_FAILURE = (
    "The workflow no longer takes the input of the run: {reasons}. Start the workflow again."
)
