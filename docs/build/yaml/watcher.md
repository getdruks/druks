---
title: "Poll a service with a Watcher file"
sidebarTitle: "Watcher"
---

A Watcher file checks a service on a schedule and publishes an event for each new item. Use [`call` or a Python `poll` function](/build/yaml/poll) to read items.

Druks only polls when a record uses `saves`, a workflow uses `onEvent` or a Python subscriber listens for that event. At startup, Druks logs each unused watcher.

A watcher can come with a service. When Druks loads the service, an admin can
select its event in **New workflow** before anyone signs in. You need no
local file for that watcher. If you disable the service, Druks omits its
watchers.

To change the poll or the schedule, [install](/operate/install-files) a local
Watcher file and restart Druks. A local file with the same
YAML `name` or the same `emits.name` replaces the watcher of the service. The file
name alone has no effect. Two local files cannot share a name or emit the
same event. A watcher cannot emit the event of a webhook.

This template uses a Python poll. Replace `<service>` with the service slug, `<call>` with a client method and `<folder>` with its folder argument.

```yaml
apiVersion: druks/v1
kind: Watcher
name: <service>-open-items
watches: <service>
runs:
  onSchedule: "*/5 * * * *"
emits:
  name: <service>.item_opened
  key: item_id
  title: title
  fields: [item_id, title]
run: |
  async def poll(client, position, folder):
      position, items = await client.<call>(position, folder)
      # The call also lists the items that a person closed.
      return position, [item for item in items if item["is_open"]]
with:
  folder: <folder>
```

## Polling and delivery

The connection card determines how the same Watcher file runs.

- **Shared key** — The default account polls once per interval.
- **Personal sign-ins** — Druks polls each sign-in that allows a subscribing app or workflow. A Python subscriber alone cannot start a personal poll. Only the owner sees that poll.

Druks runs at most one poll at a time per sign-in. Druks stores the last position for each watcher name and credential. The first position is null. Return the current position with no items to skip earlier data. Druks saves the new position before it publishes events in order.

| Failure | Position | Next action |
| --- | --- | --- |
| Poll fails before save | Unchanged | Nothing was published. The next poll starts at the old position. |
| Subscriber fails after save | Advanced | The next poll uses the new position. Retrying the failed run can send events again. |

When a provider ends a sign-in, Druks notifies the owner and stops polling that account. The poll does not fail. Reconnecting resumes from the saved position.

Check external effects before retrying. Druks sends one notification for consecutive failures until a poll succeeds.

To change the interval, install the file with another cron and restart. Keep the name to reuse the position. A new name starts from null. Removing an override restores the shipped watcher and its saved position.

[Write the poll](/build/yaml/poll) · [Use a sign-in](/build/yaml/sign-in-events)
