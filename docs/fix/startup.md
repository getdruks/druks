---
title: "The stack will not start"
---

On the server, check service status and the startup log first.

```bash
cd ~/druks
docker compose ps
docker compose logs --tail=200 web worker
```

If the dashboard opens but new runs stay scheduled, `worker` is down. Start it with `docker compose up -d worker`.

If `web` is running, run `docker compose exec web druks doctor`. Pending setup can still return a healthy result. A failed check exits with a nonzero status.

## `load_settings` fails

Read the field named in the error. `DRUKS_SECRETS_KEY` must contain one or more comma-separated, base64-encoded 32-byte keys. **Keep the original keys** to [recover stored credentials](/operate/rotate).

Move [secrets](/operate/secrets) out of `druks.toml`. Correct invalid values there or in the secrets section of `.env`. [Reapply the settings](/operate/toml) with the installer for your release.

For a [model provider key](/operate/provider-key), check that the provider ID matches the secret filename and that `web` and `worker` can read it.

## A manifest fails validation

A bad YAML file can prevent startup. [Check the file](/build/check) and correct the field in the error. While Druks still runs, admins see **Not valid** and each problem on the page of the workflow or watcher. **Inbox → Updates** lists every bad file. A new file that Druks cannot read shows only there. Druks skips invalid [Agent files](/build/agent-file) and reports them there too.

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
