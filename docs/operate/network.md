---
title: "Route dashboard and integration traffic"
sidebarTitle: "Public URLs"
---

**Keep the local dashboard private.** Local Docker runs without Caddy. Setting `urls.webhook_host` publishes no ports. Forward only the public paths you need through an HTTPS proxy or tunnel to `127.0.0.1:8001`.

| Request | Destination |
| --- | --- |
| Dashboard and internal API | Authenticated edge, then the loopback dashboard listener |
| `GET` or `POST /_external/*` | Webhook or notification receiver |
| `GET /_external/files/<file-id>` | [Signed file links](/build/python/files#give-a-provider-a-link-to-a-file) |
| `GET /media/*` | Public agent pictures only |
| `/mcp` and its discovery routes | Druks MCP server |
| `/_calls/*` | [Calls server](/operate/calls) |
| `/api/secrets/*` | Private [issuer listener](/operate/issuer) |

**Remove the identity header from public requests.** Keep Postgres, Redis and the issuer off the public listener.

## Choose addresses in druks.toml

- `urls.endpoint` — dashboard and OAuth callback base. WebSocket origins must match this host, or the request host if unset.
- `urls.webhook_host` — public hostname for external senders.
- `urls.mcp_url` — absolute MCP URL for sandboxes and calls. Defaults to the webhook host, then the dashboard. Proxied sandboxes default to `https://druks.internal/mcp`.

The secrets proxy supplies credentials only over HTTPS. For private MCP addresses, set `SECRETS_PROXY_PRIVATE_NETWORKS` on `drukbox-proxy`.

## Publish a webhook listener with hosted Caddy

Caddy binds every interface by default. If another listener uses port 443 on a different address, set `DRUKS_WEBHOOK_BIND_HOST` in `[env]` to the public address. List both IPv4 and IPv6 addresses to serve both.

1. Point an A record, such as `druks.example.com`, at the host.
2. Open inbound ports 80 and 443.
3. Set `webhook_host = "druks.example.com"` under `[urls]` in `druks.toml`.
4. [Apply the settings](/operate/toml) with the installer for your release.

Caddy obtains a Let's Encrypt certificate. Test the public routes and confirm the listener rejects dashboard requests.

## Use a separate public proxy

If your proxy owns ports 80 and 443, set `urls.webhook_host` to its public hostname. Leave the generated `.env` intact. If Caddy also runs, bind it to loopback with a [Compose override](/operate/overrides).

```yaml
services:
  caddy:
    environment:
      DRUKS_WEBHOOK_HOST: "http://127.0.0.1:8081"
      DRUKS_WEBHOOK_BIND_HOST: "127.0.0.1"
```

Load this override last on every Compose command.

- Forward `/mcp` to Druks without SSO. Preserve the bearer header.
- For calls, forward `/_calls/*` to `127.0.0.1:8002` with the WebSocket upgrade.
- Keep dashboard routes behind the identity edge.
