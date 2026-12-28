---
title: "Control browser network access"
---

Browser sessions can reach public IPv4 addresses. Drukbox blocks private and other non-global IPv4 destinations, multicast and IPv6. DNS remains available. These rules also apply to sign-in windows. If the rules fail to load, [the browser cannot start](/fix/browser-network).

## Configure an HTTP proxy

**Use a proxy that cannot reach private networks.** The container cannot check the addresses a proxy reaches on its behalf.

Set the proxy URL in the [secrets section](/operate/secrets) of `.env` as `DRUKS_BROWSER_PROXY`. You can include credentials, for example `http://user:pass@host:port`.

If the proxy has a private address, also set `DRUKS_BROWSER_PROXY_ADDRESS` to its IP and port, such as `172.17.0.1:8080`. New browser sessions can then reach that specific private destination.

Set these options under `[browser]` in `druks.toml`.

| Key | Purpose |
| --- | --- |
| `proxy_scope` | `login` (default) uses the proxy for sign-in only. Set `all` for sites that expect the same IP on later visits. |
| `timezone` | IANA zone for proxied sessions, such as `Europe/Madrid`. Match the proxy’s region. An empty value keeps the container default. |

Run `docker compose up -d` from the Compose directory. Start a new browser session to check access. With `proxy_scope = "all"`, Chat and workflow agents also use the proxy. A direct Python borrow with `BrowserSession()` keeps the sandbox IP. Without a proxy, all sessions use that IP. If a configured proxy fails, the browser fails instead of switching IPs.
