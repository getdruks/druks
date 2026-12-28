---
title: "Cal.com"
---

## Connect an API key

1. Sign in to Cal.com as the person whose event types your apps book.
2. In **Settings → Developer → API keys**, click **New**. Name the key and set an **Expiration date**. Replace the key in Druks before that date.
3. Copy the key. Paste it as the API key on the Cal.com card in **Settings → Connections**.

Druks checks the key with
[`GET /v2/me`](https://cal.com/docs/api-reference/v2/me/get-my-profile), and
the card shows the username and the email of the account.

## Access

The key inherits the user’s permissions for personal and team bookings and event types.
Use an account that manages only the bookings your apps need.

If your organization restricts API keys by role, choose a user with **Use API keys** permission. Owners and admins have it. The client uses [API v2](https://cal.com/docs/api-reference/v2/introduction).

[Cal.com events](/events/calcom) · [Cal.com client](/clients/calcom)
