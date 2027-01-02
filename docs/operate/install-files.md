---
title: "Install or change a manifest file"
---

Druks keeps the installed files in Postgres. An install or a save in the editor checks them together and makes a new release. Druks runs the release after its next start. The [agent editor](/build/agent-file#edit-or-remove-the-file) updates an Agent file immediately.

**Let affected runs finish first.** A restart cancels live runs if their workflow or a Step file they use changed or disappeared. A change to the record schema alone does not cancel runs.

## On Druks Cloud

Druks runs the server. An admin can save a Workflow file in the editor. Neither admins nor cloud owners can restart the server from the portal. The editor cannot install App files.

To run a recurring task now, [schedule an agent](/use/schedules). To test a new file yourself, [install Druks locally](/start/local).

## On your computer or server

For a file you wrote outside the editor, [check it with Compose](/build/check) first.

1. If you used the editor, the file is installed. Otherwise save the `.yaml` or `.md` file in the Compose directory (normally `~/druks`) and install it from there. Substitute your filename in the first line.

```bash
file=refunds.yaml
docker compose run --rm -v "$PWD/$file:/tmp/$file:ro" web \
  druks apps install "/tmp/$file"
```

The file replaces the installed file with the same file name, and the one with the same kind and name. Every other installed file stays. If Druks refuses the file, it prints each problem and changes nothing. A problem that another installed file already has does not stop the install. Druks prints it again. To install several files at once, mount their folder and give its path.

2. For an App file, review [table changes](/build/yaml/table-changes), then apply the schema changes.

```bash
docker compose run --rm web druks init-db
```

3. If Druks refuses a change, correct the rows or install the previous file. For all file types, restart Druks.

```bash
docker compose restart web worker
```

## Read, remove or restore files

Write the installed files to a new folder. Compose mounts `~/druks-data` at `/app/data`, so this folder is `~/druks-data/installed/` on the host.

```bash
docker compose run --rm web druks apps export /app/data/installed
```

To remove a file, delete it from that folder. `--only` removes each installed file that the folder does not hold.

```bash
docker compose run --rm web druks apps install --only /app/data/installed
```

To go back to an older release, find its ID with `druks apps releases`, export it with `--release <id>`, and install that folder with `--only`. Once a day, Druks removes the files of a release that is neither the current nor the previous one, and that no live run or failed run of the last 30 days needs. It forgets a refused install after 30 days.

Druks reads `~/druks-data/manifests/` only once, when `druks init-db` first finds manifest files there. After that, or after an install, a change in that folder does nothing.

## Check the result

For an Agent file, open **Studio → Agents → All**. If the agent is missing or unchanged, ask an admin to check **Inbox → Updates**.

For a Workflow file, open **Studio → Workflows** and select its name. The notice about the next start disappears when Druks loads the change.

For an App file, open the app from **All apps**. Admins can select the app’s gear to check setup, workflows and records under **Details**. **Edit the file** opens a read-only copy. Change your own copy and install it again.

For a watcher, [check the first poll](/fix/triggers#check-the-first-poll) before you create test data. If the app does not load, see [App installation](/fix/apps).
