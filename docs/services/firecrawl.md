---
title: "Firecrawl"
description: "Connect an API key of Firecrawl, and see what it reaches and what it spends."
---

Druks has one Firecrawl service: `firecrawl`. It acts with an API key of your
Firecrawl team. It is in an installation when an enabled app uses it or
`[services.firecrawl]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect an API key

1. In the Firecrawl dashboard, open
   [API Keys](https://www.firecrawl.dev/app/api-keys), and create a key for
   Druks.
2. Paste the key as the API key on the Firecrawl card in **Settings →
   Connections → Services**.

Druks checks the key with
[`GET /v2/team/credit-usage`](https://docs.firecrawl.dev/api-reference/endpoint/credit-usage).

## What the API key permits

A Firecrawl API key has no permissions. It acts for the whole team, and each
scrape, map, and crawl spends the credits of the team. See
[Billing](https://docs.firecrawl.dev/billing) for the credits of each call.
Druks cannot narrow the key for an app, a step, or a request, because Firecrawl
gives no key with less. So `firecrawl` gives no names for `access`.

A step of an App file that lists `firecrawl.api_key` in `secrets` holds the
whole reach of the key. The secrets proxy puts in the key only on requests to
`api.firecrawl.dev`, so the key never enters the box.

## Firecrawl in a Python app

`Firecrawl.get_client()`, from `druks.services.firecrawl`, gives the client of
the key. It makes these calls of the
[Firecrawl API](https://docs.firecrawl.dev/api-reference/v2-introduction),
version 2. Each call sends Firecrawl's JSON as it is, and returns Firecrawl's
answer. `options` holds the other fields of Firecrawl's request, such as
`formats` or `includePaths`:

- `scrape(url, options=None)`:
  [Scrape](https://docs.firecrawl.dev/api-reference/endpoint/scrape)
- `map_site(url, options=None)`:
  [Map](https://docs.firecrawl.dev/api-reference/endpoint/map)
- `start_crawl(url, options=None, *, limit)`:
  [Crawl](https://docs.firecrawl.dev/api-reference/endpoint/crawl-post), of at
  most `limit` pages
- `get_crawl(crawl_id)`:
  [Get crawl status](https://docs.firecrawl.dev/api-reference/endpoint/crawl-get),
  with the first part of the pages that the crawl scraped
- `list_crawl_pages(crawl_id)`, which reads each part through the `next` of
  the part before it, and returns the pages that the crawl scraped so far, in
  order
- `get_crawl_errors(crawl_id)`:
  [Get crawl errors](https://docs.firecrawl.dev/api-reference/endpoint/crawl-get-errors),
  the pages that the crawl could not scrape, and the pages that robots.txt
  blocked
- `cancel_crawl(crawl_id)`:
  [Cancel crawl](https://docs.firecrawl.dev/api-reference/endpoint/crawl-delete).
  The crawl keeps the pages that it scraped.

A crawl runs at Firecrawl after `start_crawl` returns its `id`. Start it in a
step of its own with no `retries`. Then read it in later steps, with
`self.sleep` between them, until its `status` is no longer `scraping`. Druks
keeps what a finished step returns, so the run reads the same crawl after a
restart. Firecrawl keeps the pages of a crawl until its `expiresAt`, 24 hours
after the crawl ends.

Firecrawl documents no idempotency key for a crawl. A start that runs again
starts a second crawl, which spends credits again. A step that stops before it
finishes runs again, so when the start gets no answer, a second crawl can run
at Firecrawl and spend credits up to its `limit`.

When Firecrawl refuses a request, the client raises `FirecrawlError`, from
`druks.services.firecrawl`. Its message names the request, and Firecrawl's
status and error. The client sends each request once, so a 429 of the
[rate limits](https://docs.firecrawl.dev/rate-limits), and a 402 of a team
with no credits left, raise `FirecrawlError` too.
