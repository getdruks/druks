---
title: "Install or change a manifest file"
---

Changes to YAML files take effect at startup. The [agent editor](/build/agent-file#edit-or-remove-the-file) updates an Agent file immediately.

**Let affected runs finish first.** A restart cancels live runs if their workflow or a Step file they use changed or disappeared. A change to the record schema alone does not cancel runs.

## On Druks Cloud

Druks runs the server. An admin can save a Workflow file in the editor. Neither admins nor cloud owners can restart the server from the portal. The editor cannot install App files.

To run a recurring task now, [schedule an agent](/use/schedules). To test a new file yourself, [install Druks locally](/start/local).

## On your computer or server

For a file you wrote outside the editor, [check it with Compose](/build/check) first.

1. If you used the editor, the file is in place. Otherwise copy the `.yaml` or `.md` file to the host’s `manifests/` directory. The default is `~/druks-data/manifests/` (`/app/data/manifests/` in the containers).
2. For an App file, review [table changes](/build/yaml/table-changes). From the Compose directory (normally `~/druks`), apply the schema changes.

```bash
docker compose run --rm web druks init-db
```

3. If Druks refuses a change, correct the rows or restore the file. For all file types, restart Druks from the Compose directory.

```bash
docker compose restart web worker
```

## Check the result

For an Agent file, open **Studio → Agents → All**. If the agent is missing or unchanged, ask an admin to check **Inbox → Updates**.

For a Workflow file, open **Studio → Workflows** and select its name. The notice about the next start disappears when Druks loads the change.

For an App file, open the app from **All apps**. Admins can select the app’s gear to check setup, workflows and records under **Details**. **Edit the file** opens a read-only copy. Make changes on the server.

For a watcher, [check the first poll](/fix/triggers#check-the-first-poll) before you create test data. If the server refuses the file, see [App installation](/fix/apps).
