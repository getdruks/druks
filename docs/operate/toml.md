---
title: "Host settings in druks.toml"
sidebarTitle: "druks.toml"
---

Edit `~/druks/druks.toml`. Keep [secrets](/operate/secrets) separate. Rerun the installer to apply changes. Use the [exact release command](/operate/upgrade#apply-an-exact-release) to keep a pinned version. Otherwise you get the saved channel.

`druks setup` writes `.env` without restarting services. Repeat `--set key.path=value` for each setting.

| Table | Purpose |
| --- | --- |
| `[identity]` | [Sign-in mode](/operate/identity), header or JWT verification |
| `[manager]` | Manager settings and optional [sign-in endpoints](/operate/mcp-access) for `/mcp` |
| `[urls]` | [Dashboard, webhook and sandbox MCP addresses](/operate/network) |
| `[apps.<name>]` | Enable or disable an installed app |
| `[services.<slug>]` | Enable a service and set its credentials |
| `[paths]` | Host data and harness configuration paths |
| `[sandbox]` | Drukbox provider, default machine, service URL, image, registry host and user, proxy and issuer addresses |
| `[sandbox.machines.<name>]` | [Machine provider and optional size](/operate/machines) |
| `[sandbox.<provider>]` | Provider environment passed through to the remote stack |
| `[browser]` | Browser egress proxy scope and timezone |
| `[traces]` | [Trace export endpoint](/operate/traces) |
| `[providers.<id>]` | [Model and key file](/operate/provider-key) for an OpenCode provider |
| `[providers.anthropic]` | The Claude sign-in method the installation offers |
| `[env]` | Additional deployment environment settings rendered verbatim |

## Timezone

Set an IANA timezone before the first table. The default is `UTC`. Personal schedules keep the user’s timezone.

```toml
timezone = "Europe/Madrid"
```

## Environment and provider tables

The installer omits blank strings. Its settings take precedence over duplicate `[env]` keys. It reports conflicts and unused provider tables.

Set [Drukbox variables](https://github.com/getdruks/drukbox) in `[sandbox.<provider>]` for the default provider and those your [machines](/operate/machines) use. Docker uses `deploy/compose.yaml` instead of `[sandbox.docker]`. On first install, Docker and exe have separate defaults. Other providers share the remote defaults.

## Disable an app or service

Set `enabled = false` in `[apps.<name>]` or `[services.<slug>]`. Druks keeps stored data. Disabled apps lose their pages and settings. Disabled services disappear from Connections and `druks doctor`.

A disabled App file still reserves its name and must pass validation. An unknown app, non-boolean flag, extra app key or disabled service with card fields prevents startup.

[How Druks loads services](/connect/access)
