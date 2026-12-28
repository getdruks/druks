---
title: "Microsoft · Watch Outlook Calendar"
---

**The built-in `outlook-calendar-new-events` watcher uses the [Microsoft Graph beta API](https://learn.microsoft.com/en-us/graph/api/event-delta?view=graph-rest-beta). Microsoft does not support beta APIs in production.**

1. As an admin, [connect Outlook Calendar](/services/microsoft).
2. In the [workflow editor](/build/editor), choose **Outlook Calendar → A new event is added**. Add a step, such as preparing a customer meeting brief. [Save and load the workflow](/operate/install-files).
3. As the calendar owner, sign in under **Settings → Connections → Outlook Calendar** and allow the workflow.
4. After the [initial sync](#check-the-initial-sync), create a meeting on your default calendar to test the workflow.

The editor adds `account` (type `outlook_calendar`) and an optional input for each field of `outlook_calendar.event_created` that a step reads.

| Field | Value |
| --- | --- |
| `event_id` | Graph's ID of the event |
| `title` | Subject of the event, or null |
| `starts_at` | Start in UTC as ISO 8601, such as `2027-04-01T09:00:00+00:00`. For an all-day event, the date of the first day, such as `2027-04-01` |
| `ends_at` | End in UTC as ISO 8601. For an all-day event, the date of the day after the last day |
| `organizer` | Lowercase address of the organizer, or null |
| `attendees` | List of the lowercase addresses of the attendees, rooms included |
| `has_outside_guests` | `true` when the organizer or an attendee has another mail domain than the address of the sign-in |

Druks ignores addresses without a domain, such as Exchange directory paths. To select meetings with outside guests, use the **YAML** tab.

```yaml
runs:
  onEvent:
    outlook_calendar.event_created:
      when: "{{ event.has_outside_guests }}"
```

## Check the initial sync

After the [first poll](/fix/triggers#check-the-first-poll), use the same database session. For this watcher, a saved position can still mean that the first sync is in progress.

```sql
SELECT a.username, v.identity->>'email' AS email,
       p.position->>'created_since' IS NOT NULL AS ready
FROM watcher_positions AS p
JOIN vault AS v ON v.id = p.secret_id
JOIN accounts AS a ON a.id = v.account_id
WHERE p.name = 'outlook-calendar-new-events' AND v.revoked_at IS NULL;
```

Wait for `ready` to show `t` for the calendar account.

## When the watcher publishes an event

The watcher checks only the default calendar every five minutes. Its first sync can take several polls. Meetings added during that sync may be missed.

A new meeting or invitation triggers one event, even if edited before the poll. A recurring series counts once. Changes, deletions and canceled events do not trigger runs.

[Graph delays](https://learn.microsoft.com/en-us/graph/delta-query-overview#processing-delays) of about five minutes or more can cause missed events. The [client](/clients/outlook-calendar) returns at most 50 events per poll and stops starting requests after 40 seconds.

HTTP 410 or `syncStateNotFound` forces a new sync. Events since the last poll can be lost. Other [poll failures](/build/yaml/poll) preserve the saved position.
