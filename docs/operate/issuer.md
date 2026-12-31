---
title: "Reach the secrets issuer from another host"
---

Use this procedure only when Drukbox runs on a separate server. With a local Drukbox, leave `issuer_url` empty to use loopback.

**The issuer uses plain HTTP. Use a private network or tailnet.** Keep the listener off the public internet.

1. Under `[sandbox]` in `druks.toml`, set `issuer_url` to an address that the Drukbox host can reach, such as `http://100.64.0.5:8001`.
2. Allow the Drukbox host to reach that address and port.
3. [Apply the settings](/operate/toml) with the installer for your release. Check `DRUKS_ISSUER_HOST` and `DRUKS_ISSUER_BIND_HOST` in the generated `.env`.

Caddy serves only `GET /api/secrets/*` on that address. The issuer verifies the sandbox bearer token. Other paths return 404.
