---
title: "Brave Search"
---

## Connect an API key

**Brave charges for the [test search](https://api-dashboard.search.brave.com/api-reference/web/search/get).** Druks requests one result to check the key.

1. Activate the Search plan under [Plans](https://api-dashboard.search.brave.com/app/subscriptions/subscribe).
2. In [API Keys](https://api-dashboard.search.brave.com/app/keys), select **Add API Key** and name it for Druks.
3. Set a monthly [usage limit](https://api-dashboard.search.brave.com/app/subscriptions/usage-limits).
4. Paste the key in **Settings → Connections → Brave Search**.

## Access

The key can call all Search plan endpoints, including web, news, image and video search and LLM Context.
Keys on the same plan share its [rate limit](https://api-dashboard.search.brave.com/documentation/guides/rate-limiting).
HTTP 402 can mean the account has no prepaid credits left or the plan reached its usage limit.
See [pricing](https://api-dashboard.search.brave.com/documentation/pricing).

[Brave Search client](/clients/brave-search)
