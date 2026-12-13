---
title: "Hunter"
description: "Connect a Hunter API key to find and verify business email addresses, and see what it reaches and what it spends."
---

Druks has one Hunter service: `hunter`. It acts with one API key of your Hunter
account. It is in an installation when an enabled app uses it or
`[services.hunter]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect an API key

1. Sign in to Hunter as the user whose credits your apps spend. On the
   [API keys](https://hunter.io/api-keys) page, create a key for Druks.
2. Paste the key as the API key on the Hunter card in **Settings → Connections →
   Services**.

Druks checks the key with
[`GET /account`](https://hunter.io/api-documentation/v2#account), which costs
no credits, and the card shows the email of the user and the name of the plan.

Hunter deletes the API keys of a Free account that nobody uses or signs in to
for a long time. Then Hunter refuses each call with HTTP 401. Create a key
again, and paste it on the card.

## What the API key permits

A Hunter API key has no permissions. It reaches each endpoint of the
[Hunter API](https://hunter.io/api-documentation/v2) as the user who made it:
it reads and changes the leads, the lists, and the sequences of the account,
and it makes and deletes API keys. Druks cannot narrow the key for an app, a
step, or a request, because Hunter gives no key with less. So `hunter` gives no
names for `access`.

Each search and verification spends the credits of the team of the user. A
domain search costs 1 credit for each 10 addresses that it returns, rounded up.
A found email costs 1 credit, and a verification 0.5 credit. Hunter charges a
domain search and an email finder only when they find an address, and a
verification only when its status is `valid`, `invalid`, or `accept_all`. The
Free plan includes 50 credits a month. A team on an older plan counts searches
and verifications apart: a domain search costs 1 search for each 10 addresses,
a found email 1 search, and a verification 1 verification. See
[Credits](https://hunter.io/api-documentation/v2#mcp-credits). The credits of
the plan, and the credits that remain, are in the answer of `GET /account`.

A step of an App file that lists `hunter.api_key` in `secrets` holds the whole
reach of the key. The secrets proxy puts in the key only on requests to
`api.hunter.io`, so the key never enters the box. The step sends the key in the
`X-API-KEY` header, as `-H "X-API-KEY: $HUNTER_API_KEY"`, so that the URL does
not hold it.

## Hunter in a Python app

`Hunter.get_client()`, from `druks.services.hunter`, gives the client of the
key. It sends the key in the `X-API-KEY` header, and makes these calls of the
Hunter API. Each call sends Hunter's parameters as they are, and returns the
`data` of Hunter's answer:

- `search_domain(domain, params=None, *, max_results)`:
  [Domain Search](https://hunter.io/api-documentation/v2#domain-search), for at
  most `max_results` of the addresses that Hunter knows at `domain`. `params`
  holds Hunter's other parameters, such as `seniority`, `department`, or
  `verification_status`.
- `find_email(domain, params)`:
  [Email Finder](https://hunter.io/api-documentation/v2#email-finder), for the
  most likely address of the person that `params` names with `first_name` and
  `last_name`, or with `full_name`
- `verify_email(email)`:
  [Email Verifier](https://hunter.io/api-documentation/v2#email-verifier)

`search_domain` reads pages of at most 100 addresses until it holds
`max_results`, or until a page holds fewer than 100. It returns the `data` of
the first page, with the addresses of each page in `emails`. Each address keeps
Hunter's `confidence`, `sources`, and `verification`. A domain where Hunter
knows no address, or a domain that Hunter does not support, gives empty
`emails`. On the Free plan, Hunter refuses a `max_results` over 10 with
`pagination_error`.

`find_email` returns the address in `email`, with Hunter's `score`, `sources`,
and `verification`. When Hunter finds no address, `email` is null and the call
costs nothing.

A found address is not a verified one. `verify_email` returns Hunter's `status`
as it is, and the client turns no status into a yes or a no. Only `valid` is a
verified address. With `accept_all`, the mail server takes mail for each
address of its domain, so Hunter cannot tell whether this one exists. With
`unknown`, Hunter could not check the address. The `verification` of a found
address holds one of `valid`, `accept_all`, and `unknown` in the same way.
`verify_email` can give a check of up to one month ago: its `verification`
holds the `date` of the check.

Hunter checks an address for at most 20 seconds. When it has not finished, it
answers HTTP 202, and `verify_email` raises `HunterError` with `status_code`
202. Call it again later: Hunter charges the calls of one verification once.
When the mail server of the address gives an answer that Hunter cannot read,
Hunter answers HTTP 222, and `verify_email` raises `HunterError` with
`status_code` 222. So verify in a step with `retries`.

Hunter saves each address that `find_email` finds, and each `valid` or
`accept_all` address that `verify_email` checks, as a lead of the account. It
does so unless you turn this off for the account in Hunter.

A step that runs again sends its request again. Hunter charges nothing for the
same search or verification again in the same billing period.

When Hunter refuses a request, the client raises `HunterError`, from
`druks.services.hunter`. Its message names the request, and Hunter's status,
error id, and details. Its `status_code` and `id` hold the status and the id of
the first error, such as 400 and `invalid_domain` when `find_email` gets a
domain that is not valid or has no MX record. `id` is empty when Hunter gives
none. See [Errors](https://hunter.io/api-documentation/v2#errors). Hunter
refuses a key that it does not know with HTTP 401, and a call when the credits
of the team are spent with HTTP 429 and `too_many_requests`. It refuses a
person who asked Hunter to stop processing their data with HTTP 451 and
`claimed_email`: do not process the data of that person either. The client
sends each request once, so a 403 of the rate limits of each endpoint raises
`HunterError` too.
