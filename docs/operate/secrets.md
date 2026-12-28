---
title: "Installation secrets"
---

Keep secrets out of `druks.toml`. The installer moves recognized secrets to `.env`. Starting Druks directly with secrets in `druks.toml` fails.

## Installer variables

Add secrets to the last section of `~/druks/.env`. The installer creates its own values once and preserves this section on later runs. Back up `.env` with the database. A local Docker installation needs no additional deployment secrets.

| Variable | Reader | From |
| --- | --- | --- |
| `DRUKS_SECRETS_KEY` | Druks | The installer. The [vault key](/operate/rotate) |
| `DRUKS_SANDBOX_SERVICE_TOKEN`, `SERVICE_TOKENS` | Druks, Drukbox | The installer. One token, under the name of each reader |
| `DRUKS_POSTGRES_PASSWORD` | Postgres, and the database URLs that Compose builds | The installer |
| `SECRETS_KEY` | Drukbox | The installer. The Drukbox key |
| `DRUKS_MANAGER_TOKEN` | Druks | You, for a configured manager |
| `REGISTRY_PASSWORD` | Drukbox | You, for private sandbox images |
| `DRUKS_BROWSER_PROXY` | Druks | You, for a browser egress proxy |
| `DRUKS_BROWSER_PROXY_ADDRESS` | Drukbox | You, for a browser egress proxy on a private address. See [Browser network access](/operate/browser) |
| `DRUKS_TRACES_HEADERS` | Druks | You, for the headers that your [trace collector](/operate/logs) requires |
| `DRUKS_DATABASE_URL`, `DRUKS_REDIS_URL` | Druks | You, only for a database or a Redis that Compose does not run |
| A provider secret, for example `EXE_API_TOKEN` | Drukbox | You |

Put sandbox provider settings under `[sandbox.<provider>]`. Put a sandbox provider secret in `.env` only. Defining it in both places causes a setup error.

Apply changes with `docker compose up -d`. Postgres reads `DRUKS_POSTGRES_PASSWORD` only when it creates the database.

## Secret files

To mount secrets as files, set `DRUKS_SECRETS_DIR` to the mounted directory, such as `/run/secrets`. The installer uses environment variables. Druks rejects a secret supplied both ways.

- Platform files use the key path, such as `secrets_key`, `database_url`, `redis_url`, `manager.token`, `sandbox.service_token`, `browser.proxy` or `traces.headers`.
- [Model provider keys](/operate/provider-key) use `providers.<id>.api_key`.
- [Service secrets](/connect/access) use `services.<slug>.<field>`.
- App secrets use `apps.<app>.<field>`, such as `apps.field_notes.sync_token`. The app must be installed and enabled. The field must be a declared `Secret`. Use `druks.toml` for `enabled`.

Restart Druks to reload files. The app form marks supplied fields **Managed by configuration**. Removing an app secret file restores the saved value, if any. Invalid fields block startup. An invalid app value can fail a settings read without disclosing the value.
