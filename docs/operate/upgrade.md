---
title: "Upgrade or roll back"
---

**Before changing versions**, back up Postgres, the data directory, `druks.toml` and `.env`. Let affected runs finish. Changes to workflow steps, order or inputs can prevent [recovery](/build/recovery).

`worker` runs every workflow. If your `compose.override.yaml` gives `web` an image with apps, a secrets directory or another mount, [give `worker` the same](/operate/overrides#use-the-image) before you upgrade.

Migration `e7a4c9b2d613` deletes existing browser sessions. If this upgrade applies that migration, sign in again and recreate shared profiles.

## Choose a channel

| Channel | What the installer installs |
| --- | --- |
| `stable` | The latest release. A new installation uses this channel |
| `main` | The newest build of `main`, the development version. It can break |

The installer remembers your channel. This example switches to the development channel.

```bash
curl -fsSL https://druks.ai/install.sh | DRUKS_CHANNEL=main bash
```

## Apply an exact release

`DRUKS_REF` applies to this installer run only. A later run without it uses the saved channel.

```bash
read -r -p "Release tag (including v): " release
curl -fsSL "https://raw.githubusercontent.com/getdruks/druks/$release/scripts/install.sh" \
  | DRUKS_REF="$release" bash
```

Use the same release tag for the installer, deployment files and sandbox image. A full commit SHA selects `sha-<full-git-sha>` for the backend and defaults to `latest` for sandboxes. Check that the image exists first.

After the installer finishes, [check the stack](/fix/startup). If you bypass the installer, [apply both database migrations](/fix/startup#a-migration-is-missing) and [build the sandbox images](/operate/images).

## Roll back

**Check schema, file and workflow compatibility first.** `init-db` only upgrades the schema. Selecting an older image cannot undo a migration.

A release whose `compose.yaml` has no `worker` runs the workflows in `web`. Before you go back to one, remove the worker, or two processes run the same workflows.

```bash
docker compose rm --stop --force worker
```

Run the exact release command with a compatible tag. A shell variable before `docker compose up` changes only that invocation. Check the installed version again after any installer run.
