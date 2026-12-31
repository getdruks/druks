---
title: "Tavily"
---

## Connect an API key

1. In the API Keys section of the
   [Tavily dashboard](https://app.tavily.com/home), add a key for Druks. Set a
   monthly limit on the key, so that Druks spends at most that many credits in
   a month.
2. Paste the key as the API key on the Tavily card in **Settings → Connections**.

Druks checks the key with
[`GET /usage`](https://docs.tavily.com/documentation/api-reference/endpoint/usage),
and the card shows the plan of the account.

## Access

The key can call every Tavily endpoint. Requests use [account credits](https://docs.tavily.com/documentation/api-credits).
The key’s monthly limit, account billing limits and [rate limits](https://docs.tavily.com/documentation/rate-limits) apply.

[Tavily client](/clients/tavily)
