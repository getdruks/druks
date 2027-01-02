import re

from jinja2 import TemplateError

from druks.durable.enums import RunState
from druks.ui.constants import FAILED, WORKING

# A save and a remove each read the current release and then make the next one from it, so one
# runs at a time. Without the lock the second one is refused, because its parent moved.
RELEASE_LOCK = "release"
# What ``druks init-db`` leaves in the folder that it read.
NOTE_NAME = "DRUKS-DOES-NOT-READ-THIS-FOLDER.txt"
NOTE = """\
Druks read the manifest files of this folder once, and keeps its own copy of them in Postgres.
It does not read the folder again, so a change here does nothing.

Write the installed files to a new folder:  druks apps export <folder>
Install the files of a folder:              druks apps install <folder>
"""
# How long the load of the files of a candidate can take, in seconds.
BUILD_TIME_LIMIT = 120
# A length or a count that Postgres and Python both hold.
LARGEST_LIMIT = 2**31 - 1
TYPES = (
    "text",
    "markdown",
    "number",
    "boolean",
    "time",
    "slug",
    "repository",
    "agent",
    "user",
    "guest",
    "file",
    "approval",
)
# An approval covers the values that a person saw: no person, and no other approval.
COVERABLE_TYPES = tuple(name for name in TYPES if name not in ("user", "guest", "approval"))
# The types whose value is no text, so no choice can be one of their values.
TYPES_WITH_NO_TEXT = ("number", "boolean", "time", "user", "file", "approval")
# What Druks gives each run under ``workflow``, beside its inputs and its outputs.
FACTS = {"started_at", "since"}
# A type can name a record, so the two names have one pattern.
RECORD_NAME = r"[A-Za-z][A-Za-z0-9_]*"
# A repository of GitHub: the characters that GitHub allows in an owner and in a name.
REPOSITORY = r"[A-Za-z0-9_-]+/[A-Za-z0-9._-]+"
# The keys of a file whose text is the slug of a service, or starts with it: ``gmail``,
# ``gmail.read``, ``gmail.get_message``. An event in ``onEvent`` starts with it too.
SERVICE_KEYS = {"type", "call", "watches", "access", "secrets"}
HOST = r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+"
# The length of a value of each type that gives no ``maxLength``.
MAX_LENGTHS = {"markdown": 64_000, "text": 2_000, "repository": 140}
# Postgres cuts a longer name of a table or a column, and says nothing.
LONGEST_NAME = 63
# What a prompt and a value read: record, workflow, workspace, now, duration and time.
# Druks gives nothing else.
ROOTS = {"record", "workflow", "workspace", "now", "duration", "time"}
EVENT_ROOTS = {"event", "now", "duration", "time"}
# Jinja lets Python report an invalid operation on the values of an expression.
TEMPLATE_ERRORS = (TemplateError, TypeError, ValueError, ArithmeticError, LookupError)
# Druks drops an event with one of these values before it reads an entry: the work of a
# person who cannot write to the repository, and a pull request from a fork. No entry
# turns these off. An event without the field is not dropped by it.
DROPPED_EVENTS = {"author_can_write": False, "is_fork": True}
# Each linter reads one script on stdin. It takes no configuration file, so a script
# gets the same findings in each folder and on each machine.
RUFF = ["ruff", "check", "--isolated", "--output-format", "json", "-"]
SHELLCHECK = ["shellcheck", "--norc", "--shell", "bash", "--format", "json", "-"]
# The prompt of an instruction with skills and no prompt.
SKILLS_PROMPT = "Follow the skills {skills}. Give the answer that the schema asks for."
# The command of each ``shell``. A script with no ``shell`` is bash.
COMMANDS = {"bash": "bash", "python": "python3"}
# How many characters of the end of its stderr a failed step shows.
STDERR_END = 2_000
# The types of an output whose ``value`` keeps the type of its expression, as a ``many``
# output and an output with ``fields`` do. An output of each other type is a text, and its
# ``value`` gives the text of the template.
TYPED = {"number", "boolean", "time"}
# How many runs can be above a run of a file on the chain of runs that started it. The
# check refuses each circle of the files, so only a long chain, or the Python code of an
# app, reaches the limit.
MAX_HOPS = 10
TIMER_WORKFLOW = "druks.manifest_timer"
# Where a person connects a sign-in and allows an app on it.
SIGN_INS_URL = "/settings/connections?service={slug}"
# How long a poll of a watcher waits before Druks stops it, in seconds.
TIME_LIMIT = 60
# What a cell and the page of a row show for a file that someone deleted.
FILE_GONE = "The file is gone."
# The state of the step that a run is at, by the state of the run, when the step has no
# checkpoint. A step with a script has none before its end.
STEP_STATES = {"running": "running", "parked": "waiting", "cancelled": "cancelled"}
# The same for a step with a checkpoint. Only such a step failed. A finished run did not
# end the step when the step had nothing to ask, or when a person stopped the run there.
BEGUN_STEP_STATES = STEP_STATES | {"failed": "failed", "finished": "skipped"}
# The longest value of an input that the first message of the chat of a run names.
LINE_LENGTH = 80
# A value that is one web address, which can be the address of a Markdown link as it is.
# Markdown takes an escape in a bare address as part of the address.
WEB_ADDRESS = re.compile(r"https?://[^\s<>()\\]+")
# How many runs the list "Recent" of Overview shows.
RECENT_RUNS = 5
# The word and the tone of a run in that list, by its state.
RECENT_STATES = {
    RunState.SCHEDULED: (WORKING, "active"),
    RunState.RUNNING: (WORKING, "active"),
    RunState.PARKED: ("Waits for an answer", "warning"),
    RunState.FINISHED: ("Finished", "neutral"),
    RunState.FAILED: (FAILED, "danger"),
    RunState.ORPHANED: (FAILED, "danger"),
    RunState.CANCELLED: ("Cancelled", "neutral"),
}
