---
title: "Cal.com"
description: "Connect a Cal.com API key, see what it reaches, and receive the bookings of Cal.com."
---

Druks has one Cal.com service: `cal_com`. It acts with the API key of one
Cal.com account, on `api.cal.com`. It is in an installation when an enabled app
uses it or `[services.cal_com]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect an API key

1. Sign in to Cal.com as the person whose event types your apps book.
2. In **Settings → Developer → API keys**, click **New**. Name the key and pick
   its **Expiration date**: 7, 30, 90, or 365 days. Cal.com refuses an expired
   key as it refuses a wrong one, so paste a new key on the card before that
   date. Cal.com emails the person 7 days and 1 day before the key expires.
3. Copy the key. Paste it as the API key on the Cal.com card in **Settings →
   Connections → Services**.

Druks checks the key with
[`GET /v2/me`](https://cal.com/docs/api-reference/v2/me/get-my-profile), and
the card shows the username and the email of the account.

## What the API key permits

The key acts as the person who created it, with each permission of that
person. It reaches each event type and booking of the person, and those of
each team of the person, as far as the role of the person in the team permits.
Cal.com gives no key with less, so `cal_com` gives no names for `access`.
Create the key as a person who manages only what your apps book.

In an organization that turns on **Restrict API keys by role**, the role of the
person needs the permission **Use API keys**. Owners and admins have it.
Cal.com keeps its Platform, Teams, and Orgs endpoints for some plans. The
client calls none of them. See the
[introduction to API v2](https://cal.com/docs/api-reference/v2/introduction).

A step of an App file that lists `cal_com.api_key` in `secrets` holds the whole
reach of the key. The secrets proxy puts in the key only on requests to
`api.cal.com`, so the key never enters the box. The step sends the
`cal-api-version` header of each endpoint itself.

## Cal.com in a Python app

`CalCom.get_client()`, from `druks.services.cal_com`, gives the client of the
API key. It makes these calls of
[Cal.com's API v2](https://cal.com/docs/api-reference/v2/introduction). Each
call sends Cal.com's JSON as it is, with the `cal-api-version` that Cal.com
documents for its endpoint, and returns the `data` of Cal.com's answer:

- `list_event_types(params=None)`:
  [List event types](https://cal.com/docs/api-reference/v2/event-types/list-event-types).
  With no `params`, the event types of the account, the hidden ones included.
- `list_slots(event_type_id, start, end, params=None)`:
  [Get available time slots for an event type](https://cal.com/docs/api-reference/v2/slots/get-available-time-slots-for-an-event-type),
  by day. `params` holds Cal.com's other query parameters, such as
  `{"timeZone": "Europe/Lisbon"}`.
- `create_booking(body)`:
  [Create a booking](https://cal.com/docs/api-reference/v2/bookings/create-a-booking)
- `reschedule_booking(booking_uid, body)`:
  [Reschedule a booking](https://cal.com/docs/api-reference/v2/bookings/reschedule-a-booking)
- `cancel_booking(booking_uid, body=None)`:
  [Cancel a booking](https://cal.com/docs/api-reference/v2/bookings/cancel-a-booking)

Cal.com reads `start` and `end` of `list_slots`, and the `start` of a booking,
in UTC. `list_slots` gives each slot in UTC, unless `params` names a
`timeZone`. Then each slot has the offset of that time zone. Book a slot with
its time in UTC.

When another booking takes the slot between `list_slots` and `create_booking`,
Cal.com refuses the booking, and the client raises `CalComError`. Read the
slots again, and offer the next free slot.

Cal.com takes no idempotency key for a booking. A create that runs again can
make a second booking. So create a booking in a step of its own with no
`retries`. A reschedule makes a new booking with a uid of its own, and Cal.com
cancels the old booking. Keep the uid of the answer. Cal.com refuses a
reschedule of the old booking, and its message names the uid of the new one.

When Cal.com refuses a request, the client raises `CalComError`, from
`druks.services.cal_com`. Its message names the request, and Cal.com's status,
error code, and message. The client sends each request once, so a 429 of the
rate limit of the key, 120 requests in a minute, raises `CalComError` too.
After a 401, for an expired or a wrong key, paste a current API key on the
card.

## Receive the bookings of Cal.com

To receive the bookings of the account, add a webhook in Cal.com:

1. Make a long random secret. Paste it in **Webhook secret** on the Cal.com
   card.
2. In **Settings → Developer → Webhooks**, add a webhook with the subscriber URL

   `https://<webhook-host>/_external/cal_com/events/`

3. Select the triggers **Booking Created**, **Booking Rescheduled**, and
   **Booking Cancelled**. Put the same secret in **Secret**. Leave the payload
   template empty, so that Cal.com sends its own payload.

This webhook sends the bookings of the booking links of the person. For the
booking links of a team, add the same webhook to the team.

Druks checks the `X-Cal-Signature-256` header of each delivery with the
secret, and refuses a delivery with no valid signature. Cal.com signs no time,
so Druks cannot refuse a copy of an old delivery. Druks ignores a delivery with
a body that it got in the last 24 hours. It acknowledges each other trigger of
Cal.com and publishes nothing for it.

The webhook publishes three events:

- `cal_com.booking_created`, for a new booking
- `cal_com.booking_rescheduled`, for the new booking of a reschedule. It also
  carries `previous_booking_uid`, the uid of the booking that Cal.com
  cancelled.
- `cal_com.booking_cancelled`. It also carries `cancellation_reason`, which is
  `null` when the cancel gives no reason.

Each event carries `booking_uid`, `event_type_id`, `starts_at`, `ends_at`,
`organizer_email`, and `attendee_emails`. For a booking link with seats,
`attendee_emails` holds the attendee of the seat only.
