---
title: "People Data Labs"
---

## Connect an API key

1. Sign in to the [API Dashboard](https://dashboard.peopledatalabs.com/api-keys)
   of People Data Labs, and click **Account** → **API Keys**. Copy the active
   key, or click **Create New Key** to make a key for Druks. See
   [Manage your API keys](https://docs.peopledatalabs.com/support/account/manage-api-keys).
2. Paste the key as the API key on the People Data Labs card in **Settings → Connections**.

Druks checks the key with
[`GET /v5/autocomplete`](https://docs.peopledatalabs.com/docs/reference-autocomplete-api),
which costs no credits.

## Access

The key can use all APIs in the account’s [plan](https://docs.peopledatalabs.com/support/billing/compare-plans).
[Field bundles](https://docs.peopledatalabs.com/docs/person-data-field-bundles) determine which data each response contains.
Successful enrichments consume [credits](https://docs.peopledatalabs.com/support/billing/how-credits-work). Check [usage limits](https://docs.peopledatalabs.com/docs/usage-limits) for each API.

[People Data Labs client](/clients/people-data-labs)
