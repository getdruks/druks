---
title: "Apollo"
---

## Connect an API key

1. In Apollo, open **Settings** → **Integrations** →
   [**API Keys**](https://developer.apollo.io/#/keys), and click
   **Create new key**.
2. Name the key. Leave **Set as master key** off, and select only the
   endpoints that your apps call:
   - `api/v1/users/api_profile`. Druks checks the key with it, so each key
     needs it.
   - `api/v1/mixed_people/api_search` for `search_people`
   - `api/v1/mixed_companies/search` for `search_organizations`
   - `api/v1/people/match` for `enrich_person`
   - `api/v1/organizations/enrich` for `enrich_organization`
3. Choose **Private** as the integration type, and click **Create API key**.
4. Copy the key. Paste it as the API key on the Apollo card in
   **Settings → Connections**.

Druks checks the key with
[`GET /api/v1/users/api_profile`](https://docs.apollo.io/reference/get-current-user-profile),
and the card shows the email of the user that the key acts as.

## Access

The key belongs to the workspace. Requests run as the [longest-serving active admin](https://docs.apollo.io/reference/authentication). A [scoped key](https://docs.apollo.io/docs/create-api-key) suffices for all four client methods.

If Apollo returns HTTP 403, check that both the key and workspace plan allow the endpoint.
Keys in the same workspace share [rate limits](https://docs.apollo.io/reference/rate-limits).
Check [credit costs](https://docs.apollo.io/docs/api-pricing) before you search or enrich records.

[Apollo client](/clients/apollo)
