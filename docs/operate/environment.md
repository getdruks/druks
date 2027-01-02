---
title: "Process environment"
---

Use [druks.toml](/operate/toml) for installation settings. The table shows process defaults. Compose overrides paths and supplies the database credentials.

| Variable | Default | Purpose |
| --- | --- | --- |
| `DRUKS_DATABASE_URL` | local `druks` Postgres | Runtime and DBOS database. A [secret](/operate/secrets) |
| `DRUKS_DATABASE_POOL_SIZE` | `20` | Connections each process keeps open for requests and workflow steps. `worker` runs the [subscribers](/build/python/events#when-subscribers-run) of half as many signals at once |
| `DRUKS_DATABASE_MAX_OVERFLOW` | `30` | Extra connections each process opens under load and closes after use |
| `DRUKS_DBOS_POOL_SIZE` | `20` | Connections in each DBOS pool. `web` has one pool and `worker` has two |
| `DRUKS_REDIS_URL` | `redis://127.0.0.1:6379/0` | Coordination, caches, and MCP sign-in state. A [secret](/operate/secrets) |
| `DRUKS_DATA_DIR` | `/var/lib/druks` | Logs, artifacts and installed skills. Compose mounts `~/druks-data` at `/app/data` by default. |
| `DRUKS_HARNESS_CONFIG_ROOT` | `~/.config/druks/harnesses` | Optional harness configuration copied into sandboxes |
| `DRUKS_LOG_LEVEL` | `INFO` | Python and DBOS log level |

Druks runs two processes, `web` and `worker`. Each can open up to
`DRUKS_DATABASE_POOL_SIZE` + `DRUKS_DATABASE_MAX_OVERFLOW` Postgres connections
and its DBOS pools. `worker` opens one more, the DBOS notification listener. With
the defaults, this is 70 connections for `web` and 91 for `worker`. Compose starts
Postgres with `max_connections=300`. Give an external database the same room.

Postgres stores workflow state and accepted webhook deliveries. Redis tracks OAuth attempts, cached tokens and sandbox startup.

`DRUKS_SKILLS_DIR` selects the shared writable directory. Its default is
`<DRUKS_DATA_DIR>/skills`.
