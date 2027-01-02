# Workflows enqueue here, and the worker runs them. A workflow whose runs wait in line
# uses SUBJECT_RUN_QUEUE.
RUN_QUEUE = "druks"
TASK_QUEUE = "druks_tasks"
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
# What web starts at once for a person, such as a chat's turn or the edit of a message whose
# button someone clicked. It has no limit, so it never waits behind a run or a task.
PLATFORM_QUEUE = "druks_platform"
# The signals that a request published. The queue runs one signal of each request at a time,
# in the order of their publishes: its partition key is the request.
SIGNALS_QUEUE = "druks_signals"
# The workflow that runs the subscribers of a queued signal.
DELIVER_SIGNAL_WORKFLOW = "signals.deliver"
# How often it runs them while one raises, and the seconds before the second time. Each later
# wait is twice as long.
SIGNAL_ATTEMPTS = 5
SIGNAL_RETRY_SECONDS = 2
# DBOS makes a pool of this many threads the default one of the worker. With no limit, a burst
# of runs starts threads until the container refuses one, and runs then fail.
WORKER_THREADS = 32
# The claim in Redis of the one answer that a round of a question takes, and how long it
# lasts. A run takes its answer and leaves the question well inside that time. A send
# that fails, or a process that dies with the claim, blocks the round no longer than that.
ANSWER_CLAIM_KEY = "run:{run}:answer:{parked_at}"
ANSWER_CLAIM_SECONDS = 60
# How long after its failure Druks keeps the files of a run, so that a person can start the run
# again on them.
RETRY_DAYS = 30
# The phase of a run that waits for the end of a usage limit, and of one that waits until
# someone adds credit to an API key.
QUOTA_WAIT_PHASE = "waiting_for_quota"
CREDIT_WAIT_PHASE = "waiting_for_credit"
# The failure a run records when a newer run replaces it.
REPLACED_FAILURE = "A newer run replaced this run."
# The lock in Redis of the starts of one workflow that must not overlap. Its holder reads
# the live runs of the workflow and commits its own run before the next start reads them.
OVERLAP_LOCK = "workflow:{kind}:overlap"
# The event of a tick of a schedule that started nothing: the earlier run of the workflow
# that had not finished. The Schedules page reads it.
EARLIER_RUN_EVENT = "earlier_run"
# The failure a run records when Druks cancels it, still parked after its ask expired.
STALE_PARKED_FAILURE = "No worker continued this workflow after its question expired."
# The failure of a run that started before Druks kept the files of each release, when the file
# of its workflow changed or went away since.
FILE_CHANGED_FAILURE = (
    "The file of the workflow changed while it worked, so it cannot go on. "
    "Start the workflow again, or continue on the current file."
)
# The failure a run records when someone continues it on the current file.
CONTINUED_FAILURE = "A new run continues this one on the current file."
# The failure of a run whose replay met a step that the code of its workflow no longer
# has at that place: the code changed while the run went on.
STEP_CHANGED_FAILURE = (
    "The code of the workflow changed while it worked. It did {recorded} where the code "
    "now does {expected}. Start it again to go on from that step."
)
# The workflow that records that failure. The run cannot: a step of its own can meet the
# same mismatch.
STEP_CHANGED_WORKFLOW = "run.record_step_change"
# The workflow of each tick of the schedule of a workflow of a file. The schedule names the
# workflow, so a new file needs no new registration at DBOS.
TICK_WORKFLOW = "manifest.tick"
# Held while the worker brings the schedules to the release.
SCHEDULES_LOCK = "schedules"
# The most characters of a task in the line that shows its run. A task is free text of any
# length, and that line is short.
TASK_LENGTH = 100
