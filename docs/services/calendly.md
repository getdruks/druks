---
title: "Calendly"
description: "Connect a Calendly personal access token, see what it reaches, and receive the bookings and the cancels of Calendly."
---

Druks has one Calendly service: `calendly`. It acts with one personal access
token of a Calendly user, on `api.calendly.com`. It is in an installation when
an enabled app uses it or `[services.calendly]` in `druks.toml` turns it on.
See [Services of Druks](/configuration#services-of-druks).

## Connect a personal access token

1. Sign in to Calendly as the user whose event types your apps use. Open the
   **Profile menu**, select **Developer**, then
   [**Personal access tokens**](https://calendly.com/app/developer?tab=personal_access_tokens),
   and select **Create personal access token**. See
   [Personal Access Tokens](https://developer.calendly.com/docs/authentication/how-to-authenticate-with-personal-access-tokens).
2. Name the token, and select the scopes that your apps need:
   - `users:read`, which Druks checks the token with, for `get_current_user`
   - `event_types:read` for `list_event_types`
   - `scheduled_events:read` for `list_scheduled_events` and `list_invitees`,
     and to receive the invitees of a webhook subscription
   - `scheduling_links:write` for `create_scheduling_link`
   - `webhooks:write` for `create_webhook_subscription` and
     `delete_webhook_subscription`
3. Enter the code that Calendly sends to your email, and copy the token.
   Calendly shows it only once.
4. Make up a webhook signing key, such as the output of `openssl rand -hex 32`.
5. On the Calendly card in **Settings → Connections → Services**, paste the
   token as the API key, and the key as the webhook signing key.

Druks checks the token with
[`GET /users/me`](https://developer.calendly.com/api-docs/calendly-api/users/get-current-user),
and the card shows the email of the user. Calendly refuses a token without
`users:read` with HTTP 403, and the message of the card names the scope.

Calendly revokes the token when the user changes the login email, the password,
or the login method of the account. Paste a new token on the card then. See the
[Frequently Asked Questions](https://developer.calendly.com/docs/getting-started/frequently-asked-questions).

## What the token permits

The token acts as the user who made it, with each of its
[scopes](https://developer.calendly.com/docs/authentication/scopes). A token
that Calendly issued before it added scopes keeps full access. Druks cannot
narrow the token for an app, a step, or a request, so `calendly` gives no names
for `access`. Give the token only the scopes that your apps need.

The role of the user in the Calendly organization decides what the token
reaches. The token of an admin or of the owner reaches the data of each member
of the organization. Calendly gives these only to an admin or the owner:

- the scheduled events of the whole organization, with `organization` in
  `params`, and those of a group, which an admin of the group also gets
- a subscription with `"scope": "organization"`, and one with
  `"scope": "group"`, which an admin of the group also gets

A member reads their own scheduled events, with `user` in `params`, and
subscribes to their own invitees, with `"scope": "user"`. Calendly refuses a
request outside the role of the user with HTTP 403 `Permission Denied`. Make the
token as an admin only when an app needs the data of the whole organization. The API, and the subscriptions to the invitees, are
on each plan of Calendly, Free included. See
[Check requirements](https://developer.calendly.com/docs/webhooks/overview#check-requirements).

A step of an App file that lists `calendly.api_key` in `secrets` holds the whole
reach of the token. The secrets proxy puts in the token only on requests to
`api.calendly.com`, so the token never enters the box.

## Receive bookings and cancels

An app subscribes with `create_webhook_subscription`. Calendly then sends each
new and each canceled invitee in the scope of the subscription to
`https://<webhook-host>/_external/calendly/events/`, signed with the webhook
signing key of the card. Calendly sends only to a public address, so set
`urls.webhook_host`, or `urls.endpoint`, before an app subscribes. See
[Webhooks](https://developer.calendly.com/docs/webhooks/overview).

Druks checks the `Calendly-Webhook-Signature` header of each delivery: the
HMAC-SHA256 of its time, a dot, and the body, with the signing key. It refuses a
delivery with another signature, or with a time more than 3 minutes from the
clock of Druks, with HTTP 401. Calendly counts a refused delivery as a failure.
After 24 hours of failures, Calendly disables the subscription.

A subscription keeps the signing key that it was created with. When you change
the key on the card, delete each subscription, and create it again. Calendly
keeps one subscription of a user for each address, a disabled one included, so
delete a subscription before you create it again.

Calendly sends no delivery id, and it can send an event more than once. Druks
publishes each event of an invitee once in 24 hours. The webhook publishes two
events:

- `calendly.invitee_created`: a person booked a meeting. It also carries
  `old_invitee_uri`, the invitee that this one replaces when the person
  rescheduled, or `null`.
- `calendly.invitee_canceled`: the person or the host canceled the booking. It
  also carries `rescheduled`, which is true when the person moved the meeting.
  Calendly then also sends `calendly.invitee_created` for the new invitee, in
  either order. See
  [Handling invitee reschedules](https://developer.calendly.com/docs/webhooks/handling-reschedules).

Each event carries `invitee_uri`, `event_uri`, `event_type_uri`, `email`,
`starts_at`, and `ends_at`. An invitee is one person on one scheduled event. A
booking does not say that the meeting took place: the person can still cancel,
move, or miss it.

A workflow starts on an event with `onEvent`, such as
`calendly.invitee_canceled: {when: "{{ event.rescheduled == false }}"}`. See
[A start by an event](/manifest-files#a-start-by-an-event).

## Calendly in a Python app

`Calendly.get_client()`, from `druks.services.calendly`, gives the client of
the token. It makes these calls of the
[Calendly API](https://developer.calendly.com/api-docs/overview/api/reference).
Each call sends Calendly's JSON as it is, and returns Calendly's answer: the
`resource` of a call on one resource, or the `collection` of a list. Calendly
names each resource by its URI, such as
`https://api.calendly.com/users/AAAAAAAAAAAAAAAA`, and each call takes a
resource by its URI:

- `get_current_user()`:
  [Get current user](https://developer.calendly.com/api-docs/calendly-api/users/get-current-user),
  with the `uri` of the user and the URI of its `current_organization`
- `list_event_types(params)`:
  [List User's Event Types](https://developer.calendly.com/api-docs/calendly-api/event-types/list-event-types).
  `params` names a `user` or an `organization`.
- `list_scheduled_events(params)`:
  [List Events](https://developer.calendly.com/api-docs/calendly-api/scheduled-events/list-scheduled-events).
  `params` names a `user`, an `organization`, or a `group`.
- `list_invitees(event_uri, params=None)`:
  [List Event Invitees](https://developer.calendly.com/api-docs/calendly-api/scheduled-events/list-event-invitees)
- `create_scheduling_link(event_type_uri)`:
  [Create Single-Use Scheduling Link](https://developer.calendly.com/api-docs/calendly-api/scheduling-links/create-scheduling-link).
  It returns the link with its `booking_url`, which books one meeting. A link
  that books nothing expires after 90 days.
- `create_webhook_subscription(body)`:
  [Create Webhook Subscription](https://developer.calendly.com/api-docs/calendly-api/webhooks/create-webhook-subscription),
  for `invitee.created` and `invitee.canceled`, to the address of Druks, with
  the signing key of the card. `body` holds the `scope`, and the URIs of the
  `organization` and of the `user` or the `group`.
- `delete_webhook_subscription(webhook_uri)`:
  [Delete Webhook Subscription](https://developer.calendly.com/api-docs/calendly-api/webhooks/delete-webhook-subscription)

A list call reads each page, 100 items at a time, and returns the items in
order. It sends the token of the next page to `api.calendly.com`, and never
follows the URL of the next page.

Calendly takes no idempotency key. A `create_scheduling_link` that runs again
makes a second link. A `create_webhook_subscription` that runs again raises
`CalendlyError` with HTTP 409, because the user already has a subscription to
the address of Druks.

When Calendly refuses a request, the client raises `CalendlyError`, from
`druks.services.calendly`. Its message names the request, and Calendly's
status, title, and message, the reason of each refused parameter, and the
scopes that the token lacks. The client sends each request once, so a 429 of
the [rate limit](https://developer.calendly.com/api-docs/overview/rate-limits),
500 requests a minute for each user of a paid plan and 50 on the Free plan,
raises `CalendlyError` too.
