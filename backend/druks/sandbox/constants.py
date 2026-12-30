import re

MAX_AGENT_TIMEOUT_SECONDS = 120 * 60  # A build's test-and-fix loop can pass an hour.
SANDBOX_HOST_LEASE_SECONDS = 270 * 60
WORKFLOW_HOST_LEASE_SECONDS = 30 * 60
# How long a command of ``Workflow.exec`` runs before Druks stops it.
EXEC_TIMEOUT_SECONDS = 600.0
WORKFLOW_HOST_RENEW_SECONDS = 5 * 60
# Drukbox downloads the base image before it answers the request for a template. The
# image can hold gigabytes.
TEMPLATE_REQUEST_TIMEOUT_SECONDS = 60 * 60
# Drukbox returns a host's labels after its delete. The usage of the installation reads them.
MACHINE_LABEL = "druks.machine"

# The per-connection rotation gate in Redis. ROTATING_PREFIX keys the flag that shuts the
# gate while a refresh runs. GATE_USERS_PREFIX keys the zset of active users, scored by
# expiry.
ROTATING_PREFIX = "druks:sandbox:rotating:"
GATE_USERS_PREFIX = "druks:sandbox:gate:users:"
# The workflow that refreshes a vault row's secret in the sandboxes that hold it, after a
# change to the row commits.
REFRESH_SANDBOX_SECRETS_WORKFLOW = "sandbox.refresh_sandbox_secrets"

# The tar excludes of every tree that Druks copies into a sandbox home. These files carry
# nothing of use into the VM. They take most of the upload time.
#
# - Claude's plugin cache writes an ``.in_use`` marker file for each *host* PID that pins
#   a plugin version. The markers of our host mean nothing in the VM's own PID space. The
#   plugin tree holds thousands of them.
# - The ``.git`` folder of a marketplace plugin checkout holds all of the repo's metadata.
# - Some plugins, such as ones with TypeScript tooling, ship ``node_modules`` that install
#   again in the VM.
# - Python bytecode in ``__pycache__`` and ``*.pyc`` depends on the host's architecture.
DEFAULT_DIR_EXCLUDES: tuple[str, ...] = (
    ".in_use",
    ".git",
    "node_modules",
    "__pycache__",
    "*.pyc",
)

# The record of the call that can use the run's rig, by the prefix of the run's tool key.
# It holds the call's box and what the rig is made from. The tool refuses the key while
# there is no record.
AGENT_RIG_KEY_PREFIX = "agent_rig:"
# The rig of a run, by run id. Every call of the run gets this host.
RUN_RIG_KEY_PREFIX = "rig:"
# The tools that the key of an agent call allows. It is the operation id of the rig route.
RIG_TOOLS = ("provision_rig",)
# A rig outlives the call that asked for it by this long. The next call of the run then
# finds it.
RIG_LEASE_MARGIN_SECONDS = 10 * 60
# The sandbox that the agents of a run share with the runs that it calls, by its name:
# the id of the first run of the run that owns it.
SHARED_SANDBOX_KEY = "sandbox:shared:{name}"
# The id of the owner of a shared sandbox that ended. The last agent that leaves the box
# then releases it, unless a retry of that run goes on.
SHARED_SANDBOX_ENDED_KEY = "sandbox:shared:{name}:ended"
# A tailcat address is "tc" and base64url text.
TAILCAT_ADDRESS_PATTERN = re.compile(r"tc[A-Za-z0-9_-]+")
