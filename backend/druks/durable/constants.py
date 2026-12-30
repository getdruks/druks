# Workflows enqueue here; execution distributes across whichever processes
# launched DBOS. A workflow whose runs wait in line uses SUBJECT_RUN_QUEUE.
RUN_QUEUE = "druks"
TASK_QUEUE = "druks_tasks"
# The DBOS workflow of the tick of a schedule has the name of its workflow or task, and this.
TICK_SUFFIX = ".scheduled"
# The DBOS statuses of a workflow that can still go on.
LIVE_STATUSES = ("ENQUEUED", "PENDING", "DELAYED", "SUSPENDED")
# The runs of a workflow whose runs on a subject wait in line. The queue runs one run of
# each workflow and subject at a time: its partition key is the workflow and the subject.
SUBJECT_RUN_QUEUE = "druks_subject_runs"
# The key in the durable arguments of a run that marks a run whose starter waits for its
# outputs. A body parameter must not use this reserved name.
CALLED_INPUT_KEY = "__called__"
# A pause holds a chat for hours, so it has its own queue, apart from runs.
PAUSE_QUEUE = "druks_chat_pauses"
# Delivery retries on its own schedule, fully decoupled from run lifecycles.
NOTIFICATIONS_QUEUE = "druks_notifications"
# The claim in Redis of the one answer that a round of a question takes, and how long it
# lasts. A run takes its answer and leaves the question well inside that time. A send
# that fails, or a process that dies with the claim, blocks the round no longer than that.
ANSWER_CLAIM_KEY = "run:{run}:answer:{parked_at}"
ANSWER_CLAIM_SECONDS = 60
# The failure a run records when a newer run replaces it.
REPLACED_FAILURE = "A newer run replaced this run."
# The failure a run records when Druks cancels it, still parked after its ask expired.
STALE_PARKED_FAILURE = "No worker continued this workflow after its question expired."
# The failure a run records when Druks cancels it at start-up, because the file of its
# workflow changed or went away while the run went on.
FILE_CHANGED_FAILURE = (
    "The file of the workflow changed while it worked, so it cannot go on. "
    "Start the workflow again."
)
# The failure of a run that Druks cancels with the run that called it, when the file of
# a calling workflow changed. The file of this run did not change.
CALLER_FILE_CHANGED_FAILURE = (
    "The file of a workflow that called this workflow changed while it worked, so Druks "
    "cancelled this workflow too. Start the calling workflow again."
)
# The failure of a run whose replay met a step that the code of its workflow no longer
# has at that place: the code changed while the run went on.
STEP_CHANGED_FAILURE = (
    "The code of the workflow changed while it worked. It did {recorded} where the code "
    "now does {expected}. Start it again to go on from that step."
)
# The workflow that records that failure. The run cannot: a step of its own can meet the
# same mismatch.
STEP_CHANGED_WORKFLOW = "run.record_step_change"
# The most characters of a task in the line that shows its run. A task is free text of any
# length, and that line is short.
TASK_LENGTH = 100
