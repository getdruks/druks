---
title: "A workflow did not start"
---

## A scheduled workflow skipped a row

Check the count in **Studio → Schedules**.

- [`skipUnchanged`](/build/yaml/schedules) skips repositories with no new commit since the last success. Push a commit, start the row manually or remove `skipUnchanged`.
- A [row with a sign-in](/build/yaml/sign-ins) runs as its owner. If the feed says the owner “cannot use the app”, ask an admin for [app access](/operate/teams). Check the next run.

## A schedule shows Skipped

An earlier run of the workflow had not finished, so the tick started nothing. Open the linked run in **Studio → Schedules**. Wait for it or stop it. To let the runs work at once, set [`overlap: true`](/build/yaml/overlap).

## Druks cannot find your sign-in

For “You have no sign-in”, select or connect your account in **Settings → Connections**. Add the row again. Rows tied to another person’s sign-in stay hidden and return a missing ID error.

## A step fails before opening a sandbox

Find the [sign-in](/build/yaml/access) or [actor](/build/yaml/as-user) in the error.

| Message | Action |
| --- | --- |
| “is revoked” | Ask the owner to reconnect the same account. This preserves the row. |
| “belongs to another person” | Ask that person to start the workflow. |
| “does not grant” | Reconnect and approve the required permissions. |
| “more than one sign-in” | The named user must allow this app on only one sign-in for that service. |
| “allows the app … no more” | The named user can allow the app again in **Settings → Connections**. |
| “cannot use the app” | Ask an admin for app access or assign a different user to the row. |
| “no user of Druks has it” | Supply a valid username with app access. |

## A watcher is missing or inactive

Ask an admin to open [Studio → Watchers](/use/watchers). Built-in watchers appear only when used.

- **Paused** — open the row and select **Resume**.
- **Nothing takes its event** — check **Studio → Map**. [Subscribe](/build/yaml/watcher) with record `saves`, workflow `onEvent` or a Python subscriber, then [install the file](/operate/install-files).
- [Personal sign-in](/build/yaml/sign-in-events) — allow a subscribing workflow or app on the service card. A Python subscriber alone cannot start polling. Reconnect revoked accounts.

## Check the first poll

As an admin, check **Latest poll** in **Studio → Watchers**. A listed watcher may still be waiting for its first poll.

To check one sign-in on default Compose, run `docker compose exec postgres psql -U druks -d druks` from `~/druks` on the server.

```sql
SELECT p.name, a.username, v.identity->>'email' AS email, p.updated_at
FROM watcher_positions AS p
JOIN vault AS v ON v.id = p.secret_id
LEFT JOIN accounts AS a ON a.id = v.account_id
WHERE v.revoked_at IS NULL
ORDER BY p.updated_at DESC;
```

A new timestamp confirms a saved position. A blank username means a shared service.

Create a test item after the first poll. Have the sign-in owner check personal runs. For shared services, check **Studio → Workflows**. For missing runs, check the event filter and [poll errors](/build/yaml/watcher#polling-and-delivery).
