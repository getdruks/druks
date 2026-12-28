---
title: "Tally"
---

## Connect an API key

1. In Tally, open **Settings → [API keys](https://tally.so/settings/api-keys)**
   and click **Create API key**. Copy the key. Tally shows it one time only.
2. Generate a webhook signing secret, for example with `openssl rand -hex 32`. Druks gives
   it to each webhook that an app adds, and checks it on each submission that
   Tally sends.
3. On the Tally card in **Settings → Connections**, paste the key as
   the API key and the secret as the webhook signing secret.

Druks checks the key with
[`GET /users/me`](https://developers.tally.so/api-reference/endpoint/users/me/get),
and the card shows the email of the user.

## Access

The key inherits the user’s permissions on every form they can access in the organization.
It stops working when the user leaves. Choose a user with access only to the required forms.

[Tally events](/events/tally) · [Tally client](/clients/tally)
