---
title: "Tally"
description: "Connect a Tally API key, receive the submissions of forms, and see what the key reaches."
---

Druks has one Tally service: `tally`. It acts with an API key of one Tally
user. It is in an installation when an enabled app uses it or
`[services.tally]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect an API key

1. In Tally, open **Settings → [API keys](https://tally.so/settings/api-keys)**
   and click **Create API key**. Copy the key. Tally shows it one time only.
2. Make up a webhook signing secret, such as 32 random characters. Druks gives
   it to each webhook that an app adds, and checks it on each submission that
   Tally sends.
3. On the Tally card in **Settings → Connections → Services**, paste the key as
   the API key and the secret as the webhook signing secret.

Druks checks the key with
[`GET /users/me`](https://developers.tally.so/api-reference/endpoint/users/me/get),
and the card shows the email of the user.

## What the API key permits

The key acts as the user who made it, with each permission of the user, on each
form that the user can open in the organization of the key. When the
permissions of the user change, the reach of the key changes with them. The key
stops working when the user leaves the organization. Tally gives a key no
scopes, so Druks cannot narrow it for an app, a step, or a request, and `tally`
gives no names for `access`. Make the key as a user who can open only the forms
that your apps need.

A step of an App file that lists `tally.api_key` in `secrets` holds the whole
reach of the key. The secrets proxy puts in the key only on requests to
`api.tally.so`, so the key never enters the box.

## Receive submissions

Tally sends each new submission of a form to
`https://<webhook-host>/_external/tally/events/` when the form has a webhook to
that URL with the signing secret of the card. An app adds such a webhook with
`create_webhook`. To add one by hand, open the form in Tally, then
**Integrations → Webhooks**. Set the endpoint URL, and turn on **Add a signing
secret** with the secret of the card. See
[Webhooks](https://tally.so/help/webhooks).

Druks checks the `Tally-Signature` header of each delivery: the HMAC-SHA256 of
the body with the signing secret, in base64. It refuses a delivery with another
signature with HTTP 401. When a delivery fails, Tally sends it again with the
same event id, and Druks publishes each event id one time.

Each submission publishes `tally.form_response`, with these fields:

- `event_id`: the id of the delivery at Tally
- `submission_id`
- `form_id`
- `fields`: the fields of the submission as Tally sends them in its
  [webhook payload](https://tally.so/help/webhooks), each with its `key`,
  `label`, `type`, and `value`. Match a field by its `key`. The `label` is the
  text of the question, which can change. A hidden field is in `fields` too. A
  file upload gives the URL of each file, and Druks downloads no file.

A Python app subscribes to the event, and an App file starts a workflow on it,
such as with
`tally.form_response: {when: "{{ event.form_id == '<form-id>' }}"}` in
`onEvent`. See
[A start by an event](/manifest-files#a-start-by-an-event).

## Tally in a Python app

`Tally.get_client()`, from `druks.services.tally`, gives the client of the card.
It makes these calls of the
[Tally API](https://developers.tally.so/api-reference/introduction). Each call
sends Tally's JSON as it is, and returns Tally's answer:

- `list_forms()`:
  [Listing forms](https://developers.tally.so/api-reference/endpoint/forms/list),
  which reads each page of the list and returns its forms in order
- `get_form(form_id)`:
  [Fetching forms](https://developers.tally.so/api-reference/endpoint/forms/get),
  with the settings and the blocks of the form
- `create_webhook(form_id)`:
  [Creating webhooks](https://developers.tally.so/api-reference/endpoint/webhooks/post),
  for each new submission of the form, to the URL of Druks, with the signing
  secret of the card. It returns the webhook with its `id`.
- `delete_webhook(webhook_id)`:
  [Deleting webhooks](https://developers.tally.so/api-reference/endpoint/webhooks/delete)

The client sends `tally-version: 2025-02-01`. Without it, a key answers in the
version of the day that someone made the key. See
[Versioning](https://developers.tally.so/api-reference/versioning).

Tally takes no idempotency key. A `create_webhook` that runs again adds a
second webhook. Tally then sends each submission two times, with two event ids,
and Druks publishes it two times. So add a webhook in a step of its own with no
`retries`, and keep its id. A `delete_webhook` that runs again raises
`TallyError` with HTTP 404.

When Tally refuses a request, the client raises `TallyError`, from
`druks.services.tally`. Its message names the request, and Tally's status and
the body of its answer. The client sends each request once, so a 429 of the
[rate limit](https://developers.tally.so/api-reference/introduction#rate-limits)
of 100 requests a minute raises `TallyError` too.
