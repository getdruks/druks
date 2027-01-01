---
title: "Allow personal MCP sign-in"
---

To let people call a public bot from their own assistant, enable browser sign-in and then enable each app. For outgoing calls from Druks agents, configure [external servers](/operate/mcp).

## Configure browser sign-in

Set all three keys under `[manager]` in `druks.toml`. A partial set stops startup. Without these keys, external assistants need [personal access tokens](/connect/tokens).

| Key | Purpose |
| --- | --- |
| `authorization_endpoint` | Sign-in page |
| `token_endpoint` | Exchange a sign-in code for tokens |
| `identity_endpoint` | Check the person’s ID and name |

Druks uses `manager.audience` as the client ID and the secret `manager.token` as the client secret. The token exchange uses PKCE and sends the secret in the form body. For identity checks, Druks sends the person’s token and authenticates with the installation’s token.

Register `/mcp/auth/callback` on `https://<urls.webhook_host>` or, without a webhook host, on `urls.endpoint`. Druks publishes discovery documents at `/.well-known/oauth-protected-resource/mcp` and `/.well-known/oauth-authorization-server/mcp`.

Keep the Redis data and `secrets_key` across restarts. Druks derives the token signing and sign-in state encryption keys from this secret. If it changes, users must sign in again.

## Enable an app

1. Set [API key billing](/operate/models) for every instruction in the app. Each provider needs a key. MCP calls app tools directly, so the bot’s model is exempt.
2. As an admin, open the app’s settings and select **Channels**. Only apps with a public bot show **MCP**.
3. Turn on **Open to people**. If a check fails, Druks names the instruction and provider. Otherwise, [connect an assistant](/connect-your-agent) and check the [available tools](/connect/mcp-identity).

Each app gets a connection and bot account. Each person gets a conversation on that connection. Turning off MCP revokes the connection and keeps the conversations. Turning it on again creates a new connection and bot account.

## Check costs

A signed-in admin can request `GET /api/apps/chat/services/mcp/costs`. The route rejects requests with an `Authorization` header.

```json
[{"app": "field_notes", "userId": "0193...", "costUsd": "1.2400"}]
```

Each row totals recorded agent call costs in USD for one app and sign-in service user ID. Totals include all MCP runs across active and revoked connections. They exclude phone calls and people who started no runs. Each request returns cumulative totals. Druks does not enforce a credit limit.
