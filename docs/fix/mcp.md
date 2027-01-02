---
title: "An assistant cannot find a tool"
---

First check which direction the request travels.

- **Claude Code or Codex calls Druks.** [Check the MCP address and sign-in method](/connect-your-agent). A personal access token gives [operator tools](/connect/tools). Browser sign-in gives only [public app tools](/connect/mcp-identity). On HTTP 401, check the token or sign in again.
- **A Druks agent calls an external tool.** Check [Settings → MCP](/operate/mcp). Connect your own account if the server requires it. For a saved agent, check [its service and server list](/use/agent-access).
- **The documentation server answers.** `https://docs.druks.ai/mcp` searches documentation. To act on your installation, use its own `/mcp` address.

## A chat, reminder or schedule is missing

A saved agent sees only its own chats, reminders and schedules for your account. Ask the agent that owns the conversation. A personal access token can act across your own chats.

## Test a self-hosted endpoint

On the server, send `curl -i -X POST http://127.0.0.1:8001/mcp`. An unauthenticated request should return HTTP 401. On HTTP 503, [start `worker`](/fix/startup#worker_unavailable-or-new-runs-stay-scheduled). If only the public address returns 404 or redirects, check [proxy routing](/operate/network).

If a sandbox cannot reach Druks, run `docker compose exec web druks doctor --sandbox` from the Compose directory. This uses a real sandbox. The `sandbox_mcp` check tests the agent’s address. A `CONNECT tunnel failed, response 403` means the secrets proxy refused it. Check [`urls.mcp_url`](/operate/network).
