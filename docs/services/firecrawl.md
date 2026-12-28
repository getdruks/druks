---
title: "Firecrawl"
---

## Connect an API key

1. In the Firecrawl dashboard, open
   [API Keys](https://www.firecrawl.dev/app/api-keys), and create a key for
   Druks.
2. Paste the key as the API key on the Firecrawl card in **Settings → Connections**.

Druks checks the key with
[`GET /v2/team/credit-usage`](https://docs.firecrawl.dev/api-reference/endpoint/credit-usage).

## Access

The key grants team-wide access. Each scrape, map and crawl uses team credits. See [billing](https://docs.firecrawl.dev/billing).

[Firecrawl client](/clients/firecrawl)
