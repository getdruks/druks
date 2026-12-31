---
title: "Replicate"
---

## Connect an API token

1. Sign in to Replicate with the account that pays for your predictions, and
   open the [API tokens](https://replicate.com/account/api-tokens) page.
2. Create a token, and give it a name such as `Druks`.
3. Paste the token as the API key on the Replicate card in **Settings → Connections**.

Druks checks the token with
[`GET /v1/account`](https://replicate.com/docs/reference/http#account.get),
and the card shows the username of the account, and whether the account is a
user or an organization.

Replace a disabled token on the card before you make another request.

## Access

The [token](https://replicate.com/docs/topics/security/api-tokens) grants access as the user or organization on the card. Replicate charges that account for predictions. Canceling a prediction can still incur a charge. See [billing](https://replicate.com/docs/topics/billing).

[Replicate client](/clients/replicate)
