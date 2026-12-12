---
title: "Exa"
description: "Connect an Exa API key, and see what it reaches."
---

Druks has one Exa service: `exa`. It acts with one API key of your Exa team.
It is in an installation when an enabled app uses it or `[services.exa]` in
`druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect an API key

1. In the Exa dashboard, on the
   [API Keys](https://dashboard.exa.ai/api-keys) page, create a key for Druks.
2. Paste the key as the API key on the Exa card in **Settings → Connections →
   Services**.

Druks checks the key with
[`GET /websets/v0/teams/me`](https://exa.ai/docs/websets/api/teams/get-team-info),
and the card shows the name of the team.

## What the API key permits

The key reaches each endpoint of the Exa API, and each request spends the
credits of the team. Druks cannot narrow the key for an app, a step, or a
request, because Exa gives a key no permissions. So `exa` gives no names for
`access`. Exa limits the key only by the rate limits and the budgets of the key
and the team, and by the credits of the team. On the API Keys page, you can
give the key a lower rate limit. When the key or the team spends its budget, or
the team its credits, Exa refuses each request with HTTP 402. See
[Billing and Rate Limits](https://exa.ai/docs/admin/billing).

A step of an App file that lists `exa.api_key` in `secrets` holds the whole
reach of the key. The secrets proxy puts in the key only on requests to
`api.exa.ai`, so the key never enters the box. The step sends the key in the
`x-api-key` header.

## Exa in a Python app

`Exa.get_client()`, from `druks.services.exa`, gives the client of the key. It
makes these calls of the [Exa API](https://exa.ai/docs/reference/search). Each
call sends Exa's JSON as it is, and returns Exa's answer:

- `search(query, num_results, body=None)`:
  [Search](https://exa.ai/docs/reference/search), for at most `num_results`
  results. `body` holds the other fields of Exa, such as `includeDomains`,
  `startPublishedDate`, and `contents`.
- `get_contents(body)`:
  [Contents](https://exa.ai/docs/reference/get-contents), for the pages that
  `body` names in `urls` or `ids`

The client adds no field that the call does not name, so a call costs what it
asks for at Exa's [prices](https://exa.ai/docs/admin/pricing).

When Exa cannot read a page, `get_contents` does not raise. Exa gives the page
in `statuses` with the status `error`, and gives the other pages in `results`.

Anyone can write a page on the web. Give the text of a page to an agent as data
to read, not as instructions to follow.

A step that runs again after an interruption sends its request again, and Exa
charges for it again.

When Exa refuses a request, the client raises `ExaError`, from
`druks.services.exa`. Its message names the request, and Exa's status, error
tag, and message. See [Error Codes](https://exa.ai/docs/admin/error-codes). The
client sends each request once, so a 429 of the rate limits raises `ExaError`
too.
