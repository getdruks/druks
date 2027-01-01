---
title: "Connect Claude Code or Codex to Druks"
sidebarTitle: "Connect an assistant"
---

Use the Model Context Protocol (MCP) to let your assistant call Druks. Choose **one** sign-in method.

- **Work as your Druks account** with a [personal access token](/connect/tokens). The assistant has your access to [operator tools](/connect/tools). Only you can [allow a workflow to use a login](/use/workflow-browser).
- **Use a public app’s tools** with [browser sign-in](/connect/mcp-identity). An admin must [enable the app](/operate/mcp-access) first.

## Choose the address

In the examples, replace `https://druks.example.com/mcp` with your [public webhook address](/operate/network) followed by `/mcp`. If there is no separate webhook host, use the dashboard address followed by `/mcp`. On the same machine as a [local installation](/start/local), use `http://127.0.0.1:8001/mcp`.

## Claude Code

For operator access, replace `<token>` with your personal access token.

```bash
claude mcp add --transport http druks https://druks.example.com/mcp --header "Authorization: Bearer <token>"
```

For browser sign-in, use this command instead.

```bash
claude mcp add --transport http druks https://druks.example.com/mcp
```

Open `/mcp` in Claude Code and select the sign-in action for Druks.
Complete the browser steps at the sign-in service and the consent page.

## Codex

For operator access, set `DRUKS_PAT` to your personal access token in the environment that starts Codex. Add this entry to `~/.codex/config.toml`.

```toml
[mcp_servers.druks]
url = "https://druks.example.com/mcp"
bearer_token_env_var = "DRUKS_PAT"
```

For browser sign-in, omit `bearer_token_env_var`. Use the assistant’s MCP sign-in action and complete the browser steps. When the token expires, sign in again.

## Check access

Ask the assistant to list the Druks tools (`tools/list`). The documentation search server at `https://docs.druks.ai/mcp` cannot act on your installation.
