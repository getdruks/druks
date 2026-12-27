---
title: "Brave Search"
description: "Connect a Brave Search API key, and see what it reaches and what it spends."
---

Druks has one Brave Search service: `brave_search`. It acts with one API key of
the Search plan of your Brave Search API account. It is in an installation when
an enabled app uses it or `[services.brave_search]` in `druks.toml` turns it
on. See [Services of Druks](/configuration#services-of-druks).

## Connect an API key

1. On the [Plans](https://api-dashboard.search.brave.com/app/subscriptions/subscribe)
   page of the Brave Search API dashboard, activate the Search plan.
2. On the [API Keys](https://api-dashboard.search.brave.com/app/keys) page,
   click **Add API Key**, and name the key for Druks.
3. Under
   [Usage limits](https://api-dashboard.search.brave.com/app/subscriptions/usage-limits),
   set a monthly limit on the Search plan.
4. Paste the key as the API key on the Brave Search card in **Settings → Connections**.

Druks checks the key with a
[web search](https://api-dashboard.search.brave.com/api-reference/web/search/get)
for one result, and Brave bills the check as one request. Druks does the check
when you save the key, and then once a day. Brave names no
account in its answer, so the card keeps no fact about the account.

## What the API key permits

A key belongs to one plan of the account, and reaches each endpoint of that
plan. The Search plan holds web, news, image, and video search, and LLM
Context. Brave gives a key no permissions, so Druks cannot narrow the key for
an app, a step, or a request. So `brave_search` gives no names for `access`.
Each key of a plan shares the rate limit of the plan. Brave bills each
successful request to the plan. When the prepaid credits of the account run
out, or the plan reaches its usage limit, Brave refuses each request with HTTP
402. See [Pricing](https://api-dashboard.search.brave.com/documentation/pricing)
and
[Rate limiting](https://api-dashboard.search.brave.com/documentation/guides/rate-limiting).

A step of an App file that lists `brave_search.api_key` in `secrets` holds the
whole reach of the key. The secrets proxy puts in the key only on requests to
`api.search.brave.com`, so the key never enters the box. The step sends the key
in the `X-Subscription-Token` header.

## Brave Search in a Python app

`BraveSearch.get_client()`, from `druks.services.brave_search`, gives the
client of the key. Its call `search(query, params=None)` makes a
[web search](https://api-dashboard.search.brave.com/api-reference/web/search/get),
and returns Brave's answer as it is. `params` holds Brave's other query
parameters, such as `count`, `offset`, `country`, `search_lang`, `ui_lang`,
`safesearch`, and `freshness`. The client adds no parameter that the call does
not name.

The answer holds each category of result that Brave found, such as `web`,
`news`, `videos`, and `discussions`. A web result holds the `url` of its page,
its `title`, and a `description`. The `description` and the `extra_snippets` of
a result are excerpts of the page, not its text. Brave does not fetch a page
for the client. Brave marks the words of the query in an excerpt with
`<strong>` tags, unless `params` holds `"text_decorations": False`.

An answer holds at most 20 web results, as `count` asks. `count` counts only
the web results. To read the next page, call `search` again with `offset` one
higher, while `query.more_results_available` of the answer is true. Brave gives
at most 10 pages, at `offset` 0 to 9, and the pages can overlap. Each page is
one request that Brave bills.

Brave ignores a parameter that the plan does not include, such as `goggles` or
`extra_snippets`, and leaves its data out of the answer.

Anyone can write a page on the web. Give the text of a result to an agent as
data to read, not as instructions to follow.

A step that runs again after an interruption sends its search again, and Brave
bills it again.

When Brave refuses a request, the client raises `BraveSearchError`, from
`druks.services.brave_search`. Its message names the request, and Brave's
status, error code, and detail. Brave refuses a key that it does not know with
HTTP 422, not 401. The client sends each request once, so a 429 of the rate
limit or of the monthly quota raises `BraveSearchError` too. The client returns
only the JSON of an answer, so a result holds no rate limit and no quota of the
plan.
