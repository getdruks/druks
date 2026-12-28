---
title: "Google · Watch Google Calendar"
---

The built-in `google-calendar-new-events` watcher checks the primary calendar of each connected account. Other calendars, including shared calendars, do not trigger this workflow.

1. As an admin, enable the [Calendar API](https://developers.google.com/workspace/calendar/api/v3/reference) and [connect Google Calendar](/services/google).
2. In the [workflow editor](/build/editor), choose **Google Calendar → A new event is added**. Add a step, such as preparing a customer meeting brief. [Save and load the workflow](/operate/install-files).
3. As the calendar owner, sign in under **Settings → Connections → Google Calendar**. Allow the workflow. Reconnect if the sign-in lacks `google_calendar.read` (`calendar.events.owned.readonly`).
4. [Check the first poll](/fix/triggers#check-the-first-poll). Create a meeting to test the workflow.

The editor adds `account` (type `google_calendar`) and an optional input for each field of `google_calendar.event_created` that a step reads.

| Field | Value |
| --- | --- |
| `event_id` | Google's ID of the event |
| `title` | Title of the event, or null |
| `starts_at` | Start as RFC 3339 in the time zone of the calendar, such as `2027-04-01T09:00:00+02:00`. For an all-day event, the date of the first day, such as `2027-04-01` |
| `ends_at` | End as RFC 3339 in the time zone of the calendar. For an all-day event, the date of the day after the last day |
| `organizer` | Lowercase address of the organizer, or null |
| `attendees` | List of the lowercase addresses of the guests, without the rooms |
| `has_outside_guests` | `true` when the organizer or a guest has another mail domain than the address of the sign-in |

To select meetings with outside guests, use the **YAML** tab. Rooms and calendar addresses under `calendar.google.com` do not count as outside guests.

```yaml
runs:
  onEvent:
    google_calendar.event_created:
      when: "{{ event.has_outside_guests }}"
```

## Which meetings count?

- New events include invitations to existing meetings and events that Gmail creates from email.
- A recurring series starts one run for the first occurrence. Changes or cancellations of individual dates do not trigger another run. An invitation to a single occurrence can trigger a run.
- Edits, replies, deletions, birthdays, focus time, out-of-office entries, working locations and events that ended before today are excluded.

## When the watcher delivers events

Druks polls every five minutes. The first poll reads the calendar without starting work. Google supplies its [sync token](https://developers.google.com/workspace/calendar/api/guides/sync) on the last page. If this takes more than 60 seconds, the next poll must start over.

Each later poll processes up to 50 new events. Druks tracks recurring meetings and keeps other event IDs through their end date in UTC. Moving a past event to today or later can make it new again.

After a pause, Druks resumes from the saved position. If Google returns HTTP 410, Druks starts a fresh sync and misses events in the gap. A revoked sign-in requires the owner to reconnect.

[Poll failures](/build/yaml/poll) · [When a retry can repeat an event](/build/yaml/watcher)
