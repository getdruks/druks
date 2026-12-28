---
title: "Process environment"
---

Use [druks.toml](/operate/toml) for installation settings. The table shows process defaults. Compose overrides paths and supplies the database credentials.

| Variable | Default | Purpose |
| --- | --- | --- |
| `DRUKS_DATABASE_URL` | local `druks` Postgres | Runtime and DBOS database. A [secret](/operate/secrets) |
| `DRUKS_DATABASE_POOL_SIZE` | `20` | Connections each process keeps open for requests and workflow steps |
| `DRUKS_DATABASE_MAX_OVERFLOW` | `30` | Extra connections each process opens under load and closes after use |
| `DRUKS_DBOS_POOL_SIZE` | `20` | Connections each process keeps for DBOS |
| `DRUKS_REDIS_URL` | `redis://127.0.0.1:6379/0` | Coordination, caches, and MCP sign-in state. A [secret](/operate/secrets) |
| `DRUKS_DATA_DIR` | `/var/lib/druks` | Logs, artifacts, manifests and installed skills. Compose mounts `~/druks-data` at `/app/data` by default. |
| `DRUKS_HARNESS_CONFIG_ROOT` | `~/.config/druks/harnesses` | Optional harness configuration copied into sandboxes |
| `DRUKS_LOG_LEVEL` | `INFO` | Python and DBOS log level |

Each Druks process can open up to `DRUKS_DATABASE_POOL_SIZE` +
`DRUKS_DATABASE_MAX_OVERFLOW` + `DRUKS_DBOS_POOL_SIZE` + 1 Postgres connections.
The extra connection is the DBOS notification listener. With the defaults, this
is 71 of the 100 connections that Postgres allows by default.

Postgres stores workflow state. Redis tracks webhook deliveries, OAuth attempts, cached tokens and sandbox startup.

`DRUKS_SKILLS_DIR` selects the shared writable directory. Its default is
`<DRUKS_DATA_DIR>/skills`.
