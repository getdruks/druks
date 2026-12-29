from datetime import timedelta

MODELS_DEV_URL = "https://models.dev/api.json"

# The credential types that read a provider's model list. The type of a ChatGPT login
# that names its plan is that plan.
API_KEY = "api_key"
LOGIN = "login"
SETUP_TOKEN = "setup_token"

# Redis keys for provider subscriptions: a pending connect flow's state while the
# operator completes it, and the per-subscription SET NX lock that serializes refresh.
CONNECT_PENDING_PREFIX = "druks:harness:connect:pending:"
REFRESH_LOCK_PREFIX = "druks:harness:refresh:"
# A person's sign-in at a provider, one for each person and provider. It outlives its
# flow, so it can still say why the sign-in ended.
SIGN_IN_PREFIX = "druks:harness:sign-in:"
SIGN_IN_TTL = timedelta(days=1)
# How long before a subscription's login expires its account is warned.
LOGIN_WARNING_MARGIN = timedelta(days=3)
# What an account reads when its subscription disconnects, and before its login expires.
SUBSCRIPTION_DISCONNECTED_MESSAGE = (
    "Your {provider} subscription is disconnected. Reconnect it in Settings → Providers."
)
LOGIN_EXPIRING_MESSAGE = (
    "Your {provider} login expires on {expires_at:%d %b %Y at %H:%M %Z}. "
    "Reconnect it in Settings → Providers before then."
)
# What an admin reads on a change to a provider key that druks.toml installed.
MANAGED_KEY_MESSAGE = (
    "druks.toml configures this provider. Change its [providers.<id>] table and its secret "
    "file providers.<id>.api_key, and restart Druks."
)

# Appended to the system prompt of every structured Claude run. Without it, an agent
# often wraps its result in another key, or passes a list as JSON text; Claude Code
# rejects the call and the agent writes its whole result again. Measured with
# claude-opus-4-8: 6 of 16 runs resubmitted without it, 0 of 16 with it.
CLAUDE_STRUCTURED_OUTPUT_INSTRUCTION = (
    "Return your result by calling the StructuredOutput tool once. Its input is the "
    "result itself: put each field of the schema at the top level of the input, and give "
    "each value its JSON type, a list as an array and an object as an object. Do not wrap "
    "the result in another key, and do not pass the result, or any field of it, as a "
    "string of JSON."
)

CLAUDE_DISALLOWED_TOOLS = (
    "CronCreate",
    "CronDelete",
    "CronList",
    "Monitor",
    "ScheduleWakeup",
)

# Appended to the prompt of an agent call that Druks retries. The retry continues the session
# of the last call that succeeded, if there is one.
# Without this, the agent reads the changes of its last attempt as the work of another run.
RETRY_PROMPT = (
    "This is a retry. Your last attempt at this task failed: {failure}\n\n"
    "That attempt can have changed the workspace and other services. Those changes are your "
    "own work, not the work of another run. Continue from them."
)

# Appended in place of RETRY_PROMPT when the retry continues the session of a call that a
# usage limit stopped. The wait released the box, so the session holds work that the new
# workspace does not.
USAGE_LIMIT_RETRY_PROMPT = (
    "This is a retry. A usage or rate limit of the provider stopped your last attempt at "
    "this task.\n\n"
    "This session holds your work up to the limit. The workspace is new: a change that you "
    "did not push is gone. Do the rest of the task, and do not repeat work that you pushed."
)

# Appended in place of RETRY_PROMPT when the retry continues the session of a call whose
# result Druks refused. An agent that reads RETRY_PROMPT in the session of its attempt can do
# the whole task again.
INVALID_OUTPUT_RETRY_PROMPT = (
    "This is a retry. Your last attempt at this task failed: {failure}\n\n"
    "This session holds the work of that attempt. Druks prepared the workspace again, so a "
    "change that you did not push can be gone. Do not repeat work that is still in place. "
    "Return a result that fits the outputs."
)

# Appended in place of USAGE_LIMIT_RETRY_PROMPT when Druks put back the files that the agent
# wrote in ``work_root``, its working directory, outside the checkouts of Druks.
USAGE_LIMIT_FILES_BACK_RETRY_PROMPT = (
    "This is a retry. A usage or rate limit of the provider stopped your last attempt at "
    "this task.\n\n"
    "This session holds your work up to the limit. The workspace is new. The files that you "
    "wrote in {work_root} are back, but not the checkouts that Druks made there, such as "
    "{work_root}/repo: a change in a checkout that you did not push is gone, and so is a "
    "file that you wrote outside {work_root}. Do the rest of the task, and do not repeat "
    "work that is still there."
)
