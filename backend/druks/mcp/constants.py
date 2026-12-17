import re

# A server's bearer token is in an environment variable named after the server. The
# emitted config holds only the variable's name, never the value.
TOKEN_ENV_PREFIX = "MCP_"
TOKEN_ENV_SUFFIX = "_TOKEN"

# A server name is the MCP config key. It is a bare TOML path segment for codex and a
# JSON object key for claude. It is also the stem of the bearer's environment variable.
# A letter first, then lowercase letters, digits, and underscores keep the name safe in
# each format. Two names then never give the same variable.
NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")

# A custom secret header name is an HTTP field name (an RFC 9110 token). The box sends
# the header with this exact name. A stray space or a colon in it fails every run.
HEADER_NAME_PATTERN = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")

# An OAuth scope token (RFC 6749 section 3.3) is printable ASCII without a space,
# a quote, or a backslash.
SCOPE_PATTERN = re.compile(r"^[\x21\x23-\x5b\x5d-\x7e]+$")

# Druks' own MCP server, as a box names it. No registry row can take this name. A row
# with it puts two servers under one key in the emitted config.
DRUKS_SERVER_NAME = "druks"
# The same server, as an agent call with a browser names it. The call reaches it with a
# key that allows only the browser tools. No registry row can take this name either.
BROWSER_SERVER_NAME = "browser"
# The same server, as an agent call that can ask for a rig names it. The call reaches it
# with a key that allows only the rig tool. No registry row can take this name either.
RIG_SERVER_NAME = "rig"
# Druks' own server, as a box that sends through the secrets proxy reaches it. No DNS
# answers the name. The proxy serves its /mcp from web on the host loopback.
PROXY_MCP_URL = "https://druks.internal/mcp"

# The longest text of one tool argument in a question to a person.
ARGUMENT_TEXT_LIMIT = 400

# What get_run gives a person for a failed run. The error can hold paths on the host and
# the provider's words. The other channels tell the person with no error details too.
RUN_FAILED_MESSAGE = "The run failed. Only the app's operator can see why."

# The header that a server's bearer fills, with its prefix. A secret header keeps its
# own name and no prefix.
BEARER_HEADER = "Authorization"
BEARER_PREFIX = "Bearer "

# Every client that registers itself pins this path as a redirect_uri. A new path orphans
# the registrations that exist.
OAUTH_CALLBACK_PATH = "/api/mcp-servers/oauth/callback"

# The deadline of discovery and client registration together. A slow provider then cannot
# hold the operator's Connect click for minutes.
OAUTH_CONNECT_DEADLINE_SECONDS = 30
