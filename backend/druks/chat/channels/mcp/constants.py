from druks.mcp.constants import DRUKS_SERVER_NAME

# The dot keeps the name outside NAME_PATTERN, so no registry server can share its vault row.
MCP_KEY_NAME = f"{DRUKS_SERVER_NAME}.mcp"
