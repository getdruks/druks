# What a notification's message says in place of its buttons once its question is over.
CLOSED_MESSAGE = "This question is closed."

# The notice that tells a person of a result in the web chat of a workflow.
RUN_FINISHED_REASON = "run.finished"

# What the run's account reads under the card of the run when the run fails and no chat
# reports it.
RUN_FAILED_MESSAGE = "Failed: {failure}"

# The notices of a run that waits: for a usage limit, and for credit on an API key.
QUOTA_WAIT_REASON = "run.quota_wait"
CREDIT_WAIT_REASON = "run.credit_wait"

# What the run's account reads under the card of the run when the run waits a long time
# for a usage limit and no chat reports it.
RUN_QUOTA_WAIT_MESSAGE = (
    "The run waits for the provider's usage limit. It continues on {resumes_at:%d %b} at "
    "{resumes_at:%H:%M %Z}. To continue sooner, change the agent's model or billing, or "
    "sign in to another account of the provider."
)

# What each admin reads when the credit of an API key is used up.
RUN_CREDIT_WAIT_MESSAGE = (
    "The credit of the {provider} API key is used up, so the workflows that use it wait. "
    "Add credit at {provider}, and they continue, usually within five minutes. To continue "
    "at once, save the key again in Settings → Providers."
)

# The names of a run's inputs: a question's id after its prefix, the name of the field of
# a text that the person can edit after its prefix, and the note's own name.
QUESTION_FIELD_PREFIX = "question:"
EDIT_FIELD_PREFIX = "edit:"
NOTE_FIELD = "note"

# The labels of the buttons that show the question before and the question after, in the
# message of an `ask` step, which shows one question at a time.
BACK_LABEL = "Back"
NEXT_LABEL = "Next"
SUBMIT_ACTION = {"id": "submit", "label": "Submit"}

# What a person reads who clicks a control that needs a note with an empty note input.
NOTE_REQUIRED_MESSAGE = "This button needs a note. Write the note, then click the button again."

# The workflow that closes the messages of a run's question, by the name a run queues it.
CLOSE_WORKFLOW = "notifications.close"

# The workflow that closes the message of a chat agent's question, by the name a chat queues it.
CLOSE_QUESTION_WORKFLOW = "notifications.close_question"

# The workflow that sends one notification, by the name a producer queues it.
SEND_WORKFLOW = "notifications.send"

# The workflow that shows the status of a run again, by the name a run queues it.
REFRESH_STATUS_WORKFLOW = "notifications.refresh_status"

# The reason of the one notification that shows the status of a run.
STATUS_REASON = "run.status"

# What the callout at the end of a run's status says while the run waits and after it
# ends, and its tone. A run that works adds no callout.
RUN_STATE_CALLOUTS = {
    "parked": ("Waiting for an answer.", "warning"),
    "finished": ("Finished.", "success"),
    "failed": ("Failed.", "danger"),
    "cancelled": ("Cancelled.", "warning"),
}

# What the callout of a parked run says when its ask has a label.
ASK_CALLOUT = "Waiting for an answer: {label}"

# The status and tone that each step in progress takes in those states of the run.
RUN_STATE_STEPS = {
    "parked": ("waiting", "active"),
    "finished": ("finished", "success"),
    "failed": ("failed", "danger"),
    "cancelled": ("cancelled", "warning"),
}

# The ends that a run announces in its own last step. DBOS records them after that step.
RUN_ENDS = ("finished", "failed")

# Druks sends a status this long after its last change. Changes that come close together
# then go out in one edit.
STATUS_DELAY_SECONDS = 1

# A status that keeps changing goes out this long after its first unsent change.
STATUS_DELAY_LIMIT_SECONDS = 5

# The lock that keeps one send of a status at a time. The id of the status names it,
# because a retry gives the status to another run.
STATUS_LOCK = "notifications:status:{status}"

# What a person reads when they cannot answer a run of an app that a team lists.
TEAM_ONLY_MESSAGE = "Only an admin or the team that uses {app} can answer this run."

# The line that takes the place of an action in a notification once its route answers.
ACTION_RUN_MESSAGE = "{username} ran {label}."

# What a person reads when the position of their click holds no action any more.
ACTION_GONE_MESSAGE = "This action already ran."

# What a person reads when another click on an action of the message still runs.
ACTION_RUNNING_MESSAGE = "An action of this message runs now. Click again when it ends."

# One action or one edit of a notification's message at a time, keyed by run.
NOTIFICATION_LOCK = "notifications:{run}:{notification}"

# What a person reads when an ask names another account as its approver.
APPROVER_ONLY_MESSAGE = "Only {approver} can answer this run."

# What a person reads when a run with no subject asked another account.
ACCOUNT_ONLY_MESSAGE = "Only {username} or an admin can answer this run."

# What a person reads who clicks in a chat whose account is not the one they are linked to.
CHAT_ACCOUNT_ONLY_MESSAGE = (
    "You are not connected to the Druks account of this conversation. Connect this service under "
    "Settings → Connections in that account, then click again."
)

# What a person reads when the run works on a row that belongs to another account.
OWNER_ONLY_MESSAGE = "Only the person who owns {key} can answer this run."
# What a person reads who answers a notification that has no question.
NO_ANSWER_MESSAGE = (
    "This notification takes no answer. Answer only a notification that offers a choice or a field."
)

# The id of each input of a block of a notification starts with the position of the block.
# Two blocks can then have fields of one name. The inputs of an approval keep the names of
# their fields.
INPUT_ID_PREFIX = "{position}."
