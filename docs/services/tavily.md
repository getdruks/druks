---
title: "Tavily"
description: "Connect a Tavily API key, and see what it reaches and what it spends."
---

Druks has one Tavily service: `tavily`. It acts with one API key of your Tavily
account. It is in an installation when an enabled app uses it or
`[services.tavily]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect an API key

1. In the API Keys section of the
   [Tavily dashboard](https://app.tavily.com/home), add a key for Druks. Set a
   monthly limit on the key, so that Druks spends at most that many credits in
   a month.
2. Paste the key as the API key on the Tavily card in **Settings → Connections →
   Services**.

Druks checks the key with
[`GET /usage`](https://docs.tavily.com/documentation/api-reference/endpoint/usage),
and the card shows the plan of the account.

## What the API key permits

A Tavily API key has no permissions. It reaches each endpoint of the Tavily API,
and each request spends the credits of the account. Druks cannot narrow the key
for an app, a step, or a request, because Tavily gives no key with less. So
`tavily` gives no names for `access`. Tavily limits the key only by its monthly
limit, by the credits and the pay-as-you-go limit of the plan, and by the
[rate limits](https://docs.tavily.com/documentation/rate-limits) of the
account. See [API Credits](https://docs.tavily.com/documentation/api-credits)
for the credits of each call.

A step of an App file that lists `tavily.api_key` in `secrets` holds the whole
reach of the key. The secrets proxy puts in the key only on requests to
`api.tavily.com`, so the key never enters the box.

## Tavily in a Python app

`Tavily.get_client()`, from `druks.services.tavily`, gives the client of the
key. It makes these calls of the Tavily API. Each call sends Tavily's JSON as it
is, and returns Tavily's answer. `options` holds the other fields of Tavily's
request, such as `include_domains`, `start_date`, or `include_raw_content`:

- `search(query, options=None, *, max_results, search_depth)`:
  [Search](https://docs.tavily.com/documentation/api-reference/endpoint/search),
  for at most `max_results` results
- `extract(urls, options=None, *, extract_depth)`:
  [Extract](https://docs.tavily.com/documentation/api-reference/endpoint/extract),
  for the pages at `urls`

Each call names its depth, because the depth sets the credits that the call
spends. The client adds no field that the call does not name. With
`auto_parameters`, Tavily can choose the `advanced` depth of a search, which
spends more credits. The client always sends the `search_depth` of the call,
and Tavily keeps it.

When Tavily cannot read a page, `extract` does not raise. Tavily gives the page
in `failed_results` with its `url` and `error`, and gives the other pages in
`results`. Tavily charges for no page in `failed_results`. When no URL of the
call is valid, Tavily refuses the call.

Anyone can write a page on the web. Give the text of a page to an agent as data
to read, not as instructions to follow.

A step that runs again after an interruption sends its request again, and
Tavily charges for it again.

When Tavily refuses a request, the client raises `TavilyError`, from
`druks.services.tavily`. Its message names the request, and Tavily's status and
error. The client sends each request once, so a 429 of the rate limits, and a
432 or 433 of a spent limit, raise `TavilyError` too.
