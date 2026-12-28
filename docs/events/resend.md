---
title: "Resend events"
---

1. In [Resend Webhooks](https://resend.com/webhooks), add this endpoint.

   `https://<webhook-host>/_external/resend/events/`

2. Select the events `email.delivered` and `email.bounced`.
3. Paste the signing secret of the webhook in **Webhook signing secret** on
   the [Resend card](/services/resend).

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
- `resend.email_bounced`, when the mail server of a recipient permanently rejects the email. See [`email.bounced`](https://resend.com/docs/webhooks/emails/bounced).

Both include `event_id` (the `svix-id`), `email_id` (the ID from `send_email`) and `to` (the affected recipients). `resend.email_bounced` also carries `bounce_type`,
`bounce_subtype`, and `bounce_message`, as Resend gives them, such as
`Permanent` and `Suppressed`. Resend does not promise the order in which the
events of an email arrive.
