---
title: "DataForSEO"
description: "Connect a DataForSEO API login and API password, and see what they permit and what they spend."
---

Druks has one DataForSEO service: `dataforseo`. It acts with the API login and
the API password of one DataForSEO account. It is in an installation when an
enabled app uses it or `[services.dataforseo]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect an API login and API password

1. In the DataForSEO dashboard, open
   [API Access](https://app.dataforseo.com/api-access). See
   [Authentication](https://docs.dataforseo.com/v3/auth/).
2. Copy the API login and the API password. DataForSEO makes the API password,
   and it is not the password of the account.
3. On the DataForSEO card in **Settings → Connections → Services**, paste the
   API login as the API login, and the API password as the API key.

Druks checks them with
[`GET /v3/appendix/user_data`](https://docs.dataforseo.com/v3/appendix/user_data/),
which DataForSEO does not charge for.

## What the API password permits

DataForSEO takes the API login and the API password for each of its APIs, and
each paid request spends the balance of the account. Druks cannot narrow them
for an app, a step, or a request, so `dataforseo` gives no names for `access`.
The page of each endpoint tells what DataForSEO charges for a request and the
rate limits of the endpoint.

A step of an App file that lists `dataforseo.api_key` in `secrets` holds the
whole reach of the API password. The secrets proxy puts in the password only on
requests to `api.dataforseo.com`, so the password never enters the box. The
step sends the key as the Basic password, as `-u "login:$DATAFORSEO_API_KEY"`,
and the proxy sends DataForSEO `Basic` of the API login of the card and the
real API password.

## DataForSEO in a Python app

`Dataforseo.get_client()`, from `druks.services.dataforseo`, gives the client of
the account. Each call sends DataForSEO one task, and returns DataForSEO's task
as it is: its `id`, its `cost` in USD, and its `result`.

- `get_google_organic_serp(keyword, *, location_code, language_code, depth, **fields)`:
  Google's search results for `keyword`, from
  [`POST /v3/serp/google/organic/live/advanced`](https://docs.dataforseo.com/v3/serp/google/organic/live/advanced/).
  `depth` is the number of results, and DataForSEO can charge more for a
  greater depth.
- `get_google_ads_search_volume(keywords, *, location_code, language_code, **fields)`:
  the Google Ads search volume of `keywords`, from
  [`POST /v3/keywords_data/google_ads/search_volume/live`](https://docs.dataforseo.com/v3/keywords_data/google_ads/search_volume/live/).

`fields` holds DataForSEO's other fields of the task, such as `tag`. When
DataForSEO answers a task with status code 40102, no search results, the client
returns the task as it is.

Call DataForSEO in a step. When the run resumes, Druks reads the task from the
checkpoint of the step. DataForSEO takes no idempotency key. A step that runs
again after an interruption asks again, and DataForSEO charges for it again.

When DataForSEO refuses a request or its task, the client raises
`DataforseoError`, from `druks.services.dataforseo`. DataForSEO answers most
refusals with HTTP 200, and gives the reason in the status code of the answer
or of the task, such as 40210 when the balance is too low. The message names
the request, the HTTP status, DataForSEO's status code and message, and the ID
of a refused task. The client sends each request once, so 40202, over the rate
limit, raises `DataforseoError` too. See
[Errors](https://docs.dataforseo.com/v3/appendix/errors/).
