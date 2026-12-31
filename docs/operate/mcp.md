---
title: "Give agents external MCP tools"
---

Use **Settings → MCP** to give agents tools from another server. To let another assistant call Druks, [connect an assistant](/connect-your-agent).

## Choose who connects

As an admin, select **Add server**. Choose a [catalog entry](/operate/mcp-catalog) or **Custom server**. **Connect a shared server before using it. Missing shared credentials can fail runs.**

| Method | Shared | Personal |
| --- | --- | --- |
| Secret headers | **Set the key** stores the headers in the vault. The Bearer field builds the `Authorization` header. | Select **Each person’s own key**. Each account sets a key on the server page. Unattended work uses the default account’s key. |
| OAuth | An admin connects one account for everyone. | Each person selects **Connect** on the server page. |

If a personal key or sign-in is missing, Druks leaves the server out of that account’s sandbox. The agent call can show a server as declared but unavailable.

## Configure OAuth

Set [`urls.endpoint`](/operate/network). If the provider restricts callbacks, register `<endpoint>/api/mcp-servers/oauth/callback`. Discovery and registration have a combined 30-second timeout. If they time out, check the named stage and retry.

By default, Druks requests every advertised scope. A provider can refuse a scope that the organization has disabled. Atlassian may display an empty consent page. Open **Permissions**, choose only the required permissions, save and reconnect. If a tool returns `insufficient_scope`, add its scope and reconnect. **Use all** restores the full list.

**Disconnect** or server removal ends access in Druks immediately. If the provider advertised a `revocation_endpoint` when you connected, Druks tries to revoke the refresh token for about four minutes. If this fails or no endpoint exists, check the provider and revoke access there.

## Servers linked to services

- [GitHub](/services/github) (`api.githubcopilot.com`) requires each account’s own sign-in.
- [Jira](/services/jira) (`mcp.atlassian.com`) uses the configured service credential for the default account. An organization admin must enable API token authentication for MCP. Other accounts use personal Jira OAuth.
- [Linear](/services/linear) (`mcp.linear.app`) needs the Linear OAuth app for personal sign-ins. Select **Connect**. The default account’s personal sign-in takes precedence over the shared login, including for scheduled runs.
