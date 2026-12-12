---
title: "Resend"
description: "Connect a Resend API key to send email, and receive the delivery events of Resend."
---

Druks has one Resend service: `resend`. It sends email with an API key of your
Resend team, and receives the events of a Resend webhook. It is in an
installation when an enabled app uses it or `[services.resend]` in `druks.toml`
turns it on. See [Services of Druks](/configuration#services-of-druks).

## Connect an API key

1. On the [Domains](https://resend.com/domains) page of Resend, add the domain
   that your apps send from, and verify it with the DNS records that Resend
   gives. Resend sends only from an address of a verified domain. Without one,
   it sends test email only, to the address of your own Resend account.
2. On the [API keys](https://resend.com/api-keys) page, create a key with the
   permission **Sending access**, and restrict it to the domain of step 1.
   Choose **Full access** only when an app makes other calls than a send.
3. Paste the key as the API key on the Resend card in **Settings → Connections
   → Services**.

Druks checks the key with
[`GET /domains`](https://resend.com/docs/api-reference/domains/list-domains).
Resend answers it only for a key with full access, and refuses a key with
sending access with `restricted_api_key`. The card shows the permission of the
key: `sending_access` or `full_access`.

## What the API key permits

A key with sending access sends email, and makes no other call. A key that you
restrict to a domain sends only from addresses of that domain. A key with full
access also reads, makes, changes, and deletes each resource of the team, such
as its domains, its API keys, and its webhooks. Druks cannot narrow a key for
an app, a step, or a request. So `resend` gives no names for `access`.

A step of an App file that lists `resend.api_key` in `secrets` holds the whole
reach of the key. The secrets proxy puts in the key only on requests to
`api.resend.com`, so the key never enters the box. Resend refuses a request
with no `User-Agent` header. curl sends one.

## Receive the events of Resend

1. On the [Webhooks](https://resend.com/webhooks) page of Resend, add a
   webhook with the endpoint URL:

   `https://<webhook-host>/_external/resend/events/`

2. Select the events `email.delivered` and `email.bounced`.
3. Paste the signing secret of the webhook in **Webhook signing secret** on
   the card.

Resend signs each delivery through Svix. Druks checks the signature with the
signing secret, as
[Svix describes](https://docs.svix.com/receiving/verifying-payloads/how-manual),
and refuses a delivery that Resend signed more than five minutes before. Resend
sends each retry of a delivery with the same `svix-id`, and Druks deduplicates
the deliveries by it. Druks acknowledges each other event of Resend and
publishes nothing for it.

The webhook publishes two events:

- `resend.email_delivered`, when the mail server of a recipient accepts the
  email. See [`email.delivered`](https://resend.com/docs/webhooks/emails/delivered).
- `resend.email_bounced`, when the mail server of a recipient refuses the email
  for good. See [`email.bounced`](https://resend.com/docs/webhooks/emails/bounced).

Each carries `event_id`, the `svix-id` of the delivery, `email_id`, the `id`
that `send_email` returned for the email, and `to`, the recipients that the
event is about. `resend.email_bounced` also carries `bounce_type`,
`bounce_subtype`, and `bounce_message`, as Resend gives them, such as
`Permanent` and `Suppressed`. Resend does not promise the order in which the
events of an email arrive.

## Resend in a Python app

`Resend.get_client()`, from `druks.services.resend`, gives the client of the
card. It makes one call of the
[Resend API](https://resend.com/docs/api-reference/introduction):

- `send_email(body, idempotency_key=...)`:
  [Send Email](https://resend.com/docs/api-reference/emails/send-email).
  `body` is Resend's JSON as it is, such as `from`, `to`, `subject`, `html`,
  `text`, and `attachments`. The call returns Resend's answer, which holds the
  `id` of the email.

An attachment holds its content in base64. Resend takes at most 40 MB of
attachments in one email, after the encoding.

Resend sends one email for each `idempotency_key` in 24 hours. A send that runs
again with the same key and the same body gets the answer of the first send,
and Resend sends nothing. The same key with another body raises `ResendError`
with HTTP 409 `invalid_idempotent_request`. So give the same key, of at most
256 characters, each time that a step sends the same email, such as a key made
from the id of the record that the email is for. After 24 hours, the same key
sends the email again.

When Resend refuses a request, the client raises `ResendError`, from
`druks.services.resend`. Its message names the request, and Resend's status,
error name, and message. Its `status_code` and `name` hold the status and the
error name. Resend refuses a `from` address of a domain that is not verified
with HTTP 403 `validation_error`. The client sends each request once, so a 429
of the [rate limit](https://resend.com/docs/api-reference/rate-limit) raises
`ResendError` too.
