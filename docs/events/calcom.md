---
title: "Cal.com events"
---

1. Generate a long random secret. Paste it into **Webhook secret** on the [Cal.com card](/services/cal-com).
2. In Cal.com, open **Settings → Developer → Webhooks**. Set the subscriber URL to `https://<webhook-host>/_external/cal_com/events/`.
3. Select **Booking Created**, **Booking Rescheduled** and **Booking Cancelled**. Paste the same secret into **Secret**. Leave the payload template empty.
4. To receive bookings from team links, add the same webhook to the team.

| Event | Extra fields |
| --- | --- |
| `cal_com.booking_created` | None |
| `cal_com.booking_rescheduled` | `previous_booking_uid` identifies the booking the new one replaces. |
| `cal_com.booking_cancelled` | `cancellation_reason` is null if the person gave no reason. |

All three events include `booking_uid`, `event_type_id`, `starts_at`, `ends_at`, `organizer_email` and `attendee_emails`. For a link with seats, only the attendee for that seat appears.

Druks rejects invalid `X-Cal-Signature-256` signatures and ignores identical bodies for 24 hours, unless [a subscriber failed](/fix/webhooks#a-subscriber-fails). Cal.com signs only the body, so older copies can pass. Druks acknowledges other triggers without publishing events.
