---
title: "Calendly events"
---

Set a [public webhook address](/operate/network) before you call [`create_webhook_subscription`](/clients/calendly). Calendly sends bookings and cancellations to `https://<webhook-host>/_external/calendly/events/`.

| Event | Extra fields |
| --- | --- |
| `calendly.invitee_created` | `old_invitee_uri` identifies the invitee this one replaces after a reschedule, or is null. |
| `calendly.invitee_canceled` | `rescheduled` is true if the invitee moved the meeting. |

Both include `invitee_uri`, `event_uri`, `event_type_uri`, `email`, `starts_at` and `ends_at`. Each invitee is one person on one scheduled event. A booking gives no proof of attendance.

A [reschedule](https://developer.calendly.com/docs/webhooks/handling-reschedules) sends both events in either order. To react only to cancellations, use `calendly.invitee_canceled: {when: "{{ event.rescheduled == false }}"}` in [`runs.onEvent`](/build/yaml/events).

## Delivery failures

Druks rejects invalid `Calendly-Webhook-Signature` signatures and timestamps more than three minutes from its clock with HTTP 401. It ignores repeat events for the same invitee for 24 hours, unless [a subscriber failed](/fix/webhooks#a-subscriber-fails). Calendly [disables subscriptions](https://developer.calendly.com/docs/webhooks/overview) after 24 hours of failures.

If you change the [signing key](/services/calendly), delete and recreate each subscription. Even a disabled subscription keeps the original key and occupies that user’s address.
