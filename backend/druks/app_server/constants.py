from datetime import timedelta

# The DBOS workflow that does one action of the app server.
ACTION_WORKFLOW = "app_server.action"
ACTION_FAILED_REASON = "app_server.action_failed"
# The DBOS workflow that gives one event to one app or Workflow file of the app server.
EVENT_WORKFLOW = "app_server.event"
EVENT_FAILED_REASON = "app_server.event_failed"
# How long core tries an action or an event again.
GIVE_UP_AFTER = timedelta(days=1)
# How long the app server keeps its answer to an event. Core asks for one no longer than a day.
EVENT_SEEN = timedelta(days=2)
# Where the app server gets its secrets. No DNS answers the name. The secrets proxy serves this
# path, and no other, from web. It is no path of druks.internal, because the proxy keeps one
# path for each name, and that one is /mcp.
SECRETS_URL = "https://apps.druks.internal/api/app-server/secrets"
# One install runs at a time, because each one starts an app server and changes web.
INSTALL_LOCK = "apps-install"
# The file of the data directory that says which app server web uses.
APP_SERVER_FILE = "app-server.json"
# The folder of the data directory with the wheels of the Python packages, each one in a
# folder that its digest names. The file says which ones the installation has, and
# the other folder holds the files of the wheel of a package.
PACKAGES_FOLDER = "apps-packages"
PACKAGES_FILE = "packages.json"
UNPACKED_FOLDER = "files"
# How large the packages of an installation can be. Web and the app server hold them in memory.
MAX_PACKAGES_BYTES = 100 * 1024**2
# What a caller reads while web is not connected to its app server yet, after a start, and
# when to ask again.
STARTING = "Druks is starting its apps. Try again in a moment."
RETRY_SOON = {"Retry-After": "5"}
# The route of web that answers each unknown path of the API. A route of an app must come
# before it.
UNKNOWN_API_PATH = "/api/{path:path}"
# The kinds of change of a table that the app server of before can live with, so it serves while
# core runs them.
SAFE_KINDS = ("create_table", "add_empty_column")
# The schema of the apps database that holds the backups of the tables that installs
# changed, and how many backups of one table core keeps.
BACKUP_SCHEMA = "druks_backup"
BACKUPS_KEPT = 3
# These rules of Squawk do not fit how core changes a table. Core runs all changes in one
# transaction, so none of them runs a second time. Core sets the lock timeout itself. And
# Druks chooses the type of the ids of its records.
_RULES_LEFT_OUT = (
    "prefer-robust-stmts",
    "require-lock-timeout",
    "require-statement-timeout",
    "prefer-bigint-over-int",
    "prefer-identity",
)
SQUAWK = ("squawk", "--reporter=json", f"--exclude={','.join(_RULES_LEFT_OUT)}")
# The name that the bearer of an app server is for at the secrets proxy.
SECRETS_HOST = "apps.druks.internal"
# What the answer of an install says about each run that waits for an answer.
RUN_GOES_ON = "The run goes on with the new code after the answer."
RUN_CANNOT_GO_ON = "The new version has no such workflow, so the run cannot go on. Cancel it."
