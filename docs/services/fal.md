---
title: "fal"
---

## Connect an API key

1. Sign in to fal. In the top-right corner of the dashboard, pick the account
   that pays for your requests: your own account or a team. A key belongs to
   the account that creates it, and each member of a team shares the keys of
   the team. See
   [Get Your API Key](https://fal.ai/docs/documentation/setting-up/authentication).
2. On the [Keys](https://fal.ai/dashboard/keys) page, click **Create Key**, and
   give the key a name such as `Druks`.
3. Choose the `API` preset. Or give the key a custom policy with only the
   permissions that `fal` uses: `models:requests:submit`,
   `models:requests:read`, and `models:requests:cancel`.
4. Copy the key. fal shows it once.
5. Paste the key as the API key on the fal card in **Settings → Connections**.

Druks checks the key with
[`GET /v1/models/pricing`](https://fal.ai/docs/platform-apis/v1/models/pricing)
for `fal-ai/flux/dev`. The check runs no model and returns no account details.

If you revoke the key or it expires, replace it on the card.

## Access

The key acts as its account, with the permissions of the key. The `API` preset
also permits the key to share requests, read the model catalog and model
analytics, run workflows, upload and download files, and create short-lived
auth tokens. When you create a key, fal can also limit it to a list of models.
You cannot change that list later. See
[Key-Based Authentication](https://fal.ai/docs/documentation/model-apis/authentication/key-based).

fal bills the requests of the key to the account. See
[Model API Pricing](https://fal.ai/docs/documentation/model-apis/pricing).
When the credit balance of the account drops below its lock threshold, fal
locks the account, and refuses each request with HTTP 403. To watch or limit
what a key spends, see
[Spending Controls](https://fal.ai/docs/documentation/organizations/spending-controls).

[fal client](/clients/fal)
