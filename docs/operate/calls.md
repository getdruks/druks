---
title: "Run the calls server"
---

Add this optional service to `~/druks/compose.override.yaml` to stream calls between Twilio and the Voice model.

```yaml
services:
  calls:
    image: ghcr.io/getdruks/druks-calls:latest
    restart: unless-stopped
    network_mode: host
    environment:
      DRUKS_URL: http://127.0.0.1:${DRUKS_WEB_PORT:-8001}
```

Run `docker compose up -d calls` from `~/druks`. Check `docker compose ps calls`. The server listens on `127.0.0.1` at `PORT` (default `8002`). `DRUKS_URL` is
the address where it reaches Druks. Without `DRUKS_URL`, it reads the Druks
address of each call from the `X-Druks-Url` header of the stream, and refuses a
stream without one. In this mode, configure the proxy to overwrite `X-Druks-Url` and discard the caller’s value. Druks supplies credentials for each call. The calls server keeps no files or keys. That includes the `/mcp` address:
`urls.mcp_url`, else `/mcp` on the webhook address. The calls server must reach
that address.

In a hosted installation, Caddy passes `/_calls/*` to the calls server, on the webhook host and on the
`:8000` listener, with the WebSocket upgrade. The call token in the path
authenticates each stream.

The image changes only when the calls server changes. A Druks upgrade therefore
restarts it, and ends its live calls, only when a new calls image exists.

[Connect Twilio and Voice](/services/calls).
