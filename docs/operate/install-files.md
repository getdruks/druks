---
title: "Install or change a manifest file"
---

Druks keeps the installed files in Postgres. An install or a save in the editor checks them together and makes a new release. A running Druks uses the release at once.

**An App file needs a restart.** So does a change of another file that alters the services or permissions an App file asks for. Until the restart, Druks stays on the release before. Files that you install or save later wait too.

A run keeps the version of the files that it started on. After a change, the editor and `druks apps install` say how many live runs go on with the earlier version. To move a failed or waiting run to your change, [continue it on the current file](/fix/runs#continue-on-the-current-file).

## On Druks Cloud

An admin can save a Workflow file in the [editor](/build/editor). The editor cannot install App files. To test an App file yourself, [install Druks locally](/start/local).

## On your computer or server

For a file you wrote outside the editor, [check it with Compose](/build/check) first.

1. If you used the editor, the file is installed. Otherwise save the `.yaml` or `.md` file in the Compose directory (normally `~/druks`) and install it from there. Substitute your filename in the first line.

```bash
file=refunds.yaml
docker compose run --rm -v "$PWD/$file:/tmp/$file:ro" web \
  druks apps install "/tmp/$file"
```

The file replaces the installed file with the same file name, and the one with the same kind and name. Every other installed file stays. If Druks refuses the file, it prints each problem and changes nothing. A problem that another installed file already has does not stop the install. Druks prints it again. To install several files at once, mount their folder and give its path.

For an App file, go on with the next two steps.

**Let the live runs of the app finish first.** If you change both the records and a workflow of the file, the live runs of that workflow fail after the restart.

2. Review [table changes](/build/yaml/table-changes), then apply the schema changes.

```bash
docker compose run --rm web druks init-db
```

3. If Druks refuses a change, correct the rows or install the previous file. Then restart Druks.

```bash
docker compose restart web worker
```

## Read, remove or restore files

Write the installed files to a new folder. Compose mounts `~/druks-data` at `/app/data`, so this folder is `~/druks-data/installed/` on the host.

```bash
docker compose run --rm web druks apps export /app/data/installed
```

To remove a file, delete it from that folder. `--only` removes each installed file that the folder does not hold. If you change or remove an App file this way, apply the schema changes and restart Druks as above.

```bash
docker compose run --rm web druks apps install --only /app/data/installed
```

To go back to an older release, find its ID with `druks apps releases`, export it with `--release <id>`, and install that folder with `--only`. Once a day, Druks removes the files of a release that is neither the current nor the previous one, and that no live run or failed run of the last 30 days needs. It forgets a refused install after 30 days.

Druks reads `~/druks-data/manifests/` only once, when `druks init-db` first finds manifest files there. After that, or after an install, a change in that folder does nothing.

## Check the result

For an Agent file, open **Studio → Agents → All**. If the agent is missing or unchanged, ask an admin to check **Inbox → Updates**.

For a Workflow file, open **Studio → Workflows** and select its name. A notice about the next start means that the change waits for the restart of a changed App file.

For an App file, open the app from **All apps**. Admins can select the app’s gear to check setup, workflows and records under **Details**. **Edit the file** opens a read-only copy. Change your own copy and install it again.

For a watcher, [check the first poll](/fix/triggers#check-the-first-poll) before you create test data. If the app does not load, see [App installation](/fix/apps).
