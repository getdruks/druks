---
title: "The stack will not start"
---

On the server, check service status and the startup log first.

```bash
cd ~/druks
docker compose ps
docker compose logs --tail=200 web worker
```

If `web` is running, run `docker compose exec web druks doctor`. Pending setup can still return a healthy result. A failed check exits with a nonzero status.

## `WORKER_UNAVAILABLE` or new runs stay scheduled

`web` serves the dashboard without `worker`. App pages, webhooks, MCP calls and service connections need `worker`, so without it they answer 503 `WORKER_UNAVAILABLE`. A restart of `worker` takes a few seconds, and then they answer again. If the error stays, find the reason at the end of the worker log.

```bash
docker compose ps worker
docker compose logs --tail=200 worker
docker compose up -d worker
```

## `VERSION_MISMATCH`

`web` and `worker` run different builds of Druks. Give both the same image in `compose.override.yaml`, then run `docker compose up -d web worker`.

## `load_settings` fails

Read the field named in the error. `DRUKS_SECRETS_KEY` must contain one or more comma-separated, base64-encoded 32-byte keys. **Keep the original keys** to [recover stored credentials](/operate/rotate).

Move [secrets](/operate/secrets) out of `druks.toml`. Correct invalid values there or in the secrets section of `.env`. [Reapply the settings](/operate/toml) with the installer for your release.

For a [model provider key](/operate/provider-key), check that the provider ID matches the secret filename and that `web` and `worker` can read it.

## A manifest fails validation

Druks checks a file before it installs it. A later change of `druks.toml` or a newer Druks can make an installed YAML file fail when `worker` starts. The worker log names each problem. [Install a corrected file](/operate/install-files#on-your-computer-or-server), which also works while `worker` is down and for one of several bad files at a time. `worker` starts when the last YAML file is correct.

**Inbox → Updates** lists each bad file that the last install kept, and its page shows **Not valid** and each problem. It also lists the files that `druks init-db` refused when it first read the `manifests/` folder. In that case Druks runs with no YAML file of the folder until you install it, in one install or one file at a time. To drop the files that you do not install, [install the rest with `--only`](/operate/install-files#read-remove-or-restore-files). If `druks.toml` has an `[apps.<name>]` table for one of those App files, Druks starts only after the install. Druks skips invalid [Agent files](/build/agent-file) and reports them there too.

## Postgres or Redis is unreachable

```bash
docker compose ps postgres redis
docker compose logs --tail=200 postgres redis
docker compose exec web druks doctor
```

**Preserve the Postgres volume.** It contains the workflow state. Losing Redis can interrupt sign-ins, webhook processing and sandbox startup.

## A migration is missing

The installer applies both sets of migrations. If you deploy manually, [back up first](/operate/upgrade) and run these commands before starting the new images.

```bash
docker compose run --rm web druks init-db
docker compose run --rm drukbox .venv/bin/alembic upgrade head
docker compose up -d
```

`druks doctor` checks the Druks schema under `migrations` and each installed app under `<app>:migrations`. Missing or outdated revisions fail the check. A revision unknown to an older image can pass with a notice. Check schema compatibility before a [rollback](/operate/upgrade).
