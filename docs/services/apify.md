---
title: "Apify"
---

## Connect an API token

Use a [token with limited permissions](https://docs.apify.com/account/api-tokens/limited-permissions).

1. Go to
   [**Settings → API & Integrations**](https://console.apify.com/settings/integrations),
   and select **Create a new token**.
2. Choose an expiration date. Replace the token in Druks before it expires.
3. Turn on **Limit token permissions**. Under **Resource-specific
   permissions**, add each Actor that your apps run, and give it the **Run**
   permission.
4. Turn on **Allow this token to access default run storages**. This lets Druks read each run’s dataset.
5. Under **Running Actors**, select **Restricted access**.
6. Select **Create**, and copy the token. Apify Console shows it only once.
   Paste it as the API key on the Apify card in **Settings → Connections**.

Druks checks the token with
[`GET /v2/users/me`](https://docs.apify.com/api/v2/users-me-get), and shows the account username if available.

## Access

The token can run the selected Actors and read and write their default storage.
The account-level **Run** permission lets apps run any Actor in the account or Apify Store.

**Restricted access** limits each Actor to the API token’s permissions. The default **Full access** gives the Actor access to all account data. Check the Actor log for `insufficient permissions` if a restricted run fails.
See [restricted runs](https://docs.apify.com/actors/running/restricted-access).

Apify charges the connected account. Pass `maxTotalChargeUsd` in the `params` argument of `start_run` to set a spending limit. HTTP 402 can indicate a [plan limit](https://docs.apify.com/platform/limits), such as total memory across runs.

[Apify client](/clients/apify)
