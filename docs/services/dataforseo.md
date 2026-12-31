---
title: "DataForSEO"
---

## Connect an API login and API password

1. In the DataForSEO dashboard, open
   [API Access](https://app.dataforseo.com/api-access). See
   [Authentication](https://docs.dataforseo.com/v3/auth/).
2. Copy the API login and the API password. Use the generated API password. Keep your dashboard password private.
3. On the DataForSEO card in **Settings → Connections**, paste the
   login into **API login** and the API password into **API key**.

Druks checks them with
[`GET /v3/appendix/user_data`](https://docs.dataforseo.com/v3/appendix/user_data/),
which DataForSEO does not charge for.

## Access

These credentials grant access to all DataForSEO APIs. Each paid request uses the account balance.
Check the price and rate limit on the endpoint’s reference page.

[DataForSEO client](/clients/dataforseo)
