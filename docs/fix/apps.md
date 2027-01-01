---
title: "An app will not load"
---

If the app is missing, ask an admin to check [team access](/operate/teams). On Cloud, ask the cloud owner which apps the server runs. On your own server, check [whether the app is enabled](/operate/toml#disable-an-app-or-service).

## A Python app fails at startup

On your server, check `docker compose logs web worker` for these errors.

- The entry-point key does not equal `App.name`.
- Duplicate installed distributions register the same name.
- The entry point does not resolve to an `App` subclass.
- An app table does not have its `<name>_` prefix.
- A capability is in `workflow.py` or `webhook.py` instead of a discoverable
  `workflows.py` or `webhooks.py` leaf.
- The app import raised an error.

Check the [app package](/build/python/package) against the entry point.

## The tables of an App file do not match the file

At startup, `web` and `worker` check the tables without changing them. If a table differs, the error names the file and the required change.

```text
The tables of the App file 'peer_tracker' do not match the file. `druks init-db` would add the column 'notes' to the table 'peer_tracker_peer'. To start Druks without the app, set `enabled = false` under `[apps.peer_tracker]` in druks.toml.
Run `druks init-db`, then start Druks again.
```

Review the [schema changes](/build/yaml/table-changes), then [install the App file](/operate/install-files). If `druks init-db` refuses a change, correct the rows or restore the file before retrying.

To start the server without that app, [disable it](/operate/toml#disable-an-app-or-service). Druks skips the table check for the disabled app.
