---
title: "Resend"
---

## Connect an API key

1. On the [Domains](https://resend.com/domains) page of Resend, add the domain
   that your apps send from, and verify it with the DNS records that Resend
   gives. Resend sends only from an address of a verified domain. Without one,
   it sends test email only, to the address of your own Resend account.
2. On the [API keys](https://resend.com/api-keys) page, create a key with the
   permission **Sending access**, and restrict it to the domain of step 1.
   Choose **Full access** only when an app makes other calls than a send.
3. Paste the key as the API key on the Resend card in **Settings → Connections**.

For incoming events, add the endpoint’s **Webhook signing secret**. Leave it empty for sending only.

Druks checks [`GET /domains`](https://resend.com/docs/api-reference/domains/list-domains).
It recognizes `restricted_api_key` as a valid sending key. Check the permission on the service page.

## Access

- `sending_access` sends mail only. A domain restriction limits the sender addresses.
- `full_access` also manages team resources, including domains, API keys and webhooks.

[Resend events](/events/resend) · [Resend client](/clients/resend)
