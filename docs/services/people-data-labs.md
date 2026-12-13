---
title: "People Data Labs"
description: "Connect a People Data Labs API key to enrich one person or company, and see what it reaches and what it spends."
---

Druks has one People Data Labs service: `people_data_labs`. It acts with one
API key of your People Data Labs account. It is in an installation when an
enabled app uses it or `[services.people_data_labs]` in `druks.toml` turns it
on. See [Services of Druks](/configuration#services-of-druks).

## Connect an API key

1. Sign in to the [API Dashboard](https://dashboard.peopledatalabs.com/api-keys)
   of People Data Labs, and click **Account** → **API Keys**. Copy the active
   key, or click **Create New Key** to make a key for Druks. Each plan allows a
   number of keys, and a Free plan allows one. See
   [Manage your API keys](https://docs.peopledatalabs.com/support/account/manage-api-keys).
2. Paste the key as the API key on the People Data Labs card in **Settings →
   Connections → Services**.

Druks checks the key with
[`GET /v5/autocomplete`](https://docs.peopledatalabs.com/docs/reference-autocomplete-api),
which spends no credits. People Data Labs names no account in its answers, so
the card keeps no fact.

## What the API key permits

People Data Labs documents no permissions for a key. The key reaches each API
that the plan of the account includes, and each match of an enrichment spends a
credit of the account. Druks cannot narrow the key for an app, a step, or a
request. So `people_data_labs` gives no names for `access`. The plan and the
contract of the account set the rest:

- The field bundles of the account set which fields an answer holds. A Free
  plan includes no contact data. See
  [Person Data Field Bundles](https://docs.peopledatalabs.com/docs/person-data-field-bundles)
  and [Compare plans](https://docs.peopledatalabs.com/support/billing/compare-plans).
- The credits of the account set how many matches the key gets. See
  [How credits work](https://docs.peopledatalabs.com/support/billing/how-credits-work).
- The key has a rate limit for each API. See
  [Usage Limits](https://docs.peopledatalabs.com/docs/usage-limits).

A step of an App file that lists `people_data_labs.api_key` in `secrets` holds
the whole reach of the key. The secrets proxy puts in the key only on requests
to `api.peopledatalabs.com`, so the key never enters the box. The step sends
the key in the `X-Api-Key` header, as
`-H "X-Api-Key: $PEOPLE_DATA_LABS_API_KEY"`.

## People Data Labs in a Python app

`PeopleDataLabs.get_client()`, from `druks.services.people_data_labs`, gives
the client of the key. It makes these calls of the
[People Data Labs API](https://docs.peopledatalabs.com/docs/introduction),
version 5. Each call finds one record, sends People Data Labs' parameters as
they are, and returns People Data Labs' answer. `params` holds the match inputs
of the call, such as `email`, `profile`, or `name` and `company`, and the other
parameters of People Data Labs, such as `required` and `data_include`:

- `enrich_person(params, *, min_likelihood)`:
  [Person Enrichment API](https://docs.peopledatalabs.com/docs/reference-person-enrichment-api)
- `enrich_company(params, *, min_likelihood)`:
  [Company Enrichment API](https://docs.peopledatalabs.com/docs/reference-company-enrichment-api)

People Data Labs gives each match a `likelihood` from 1 to 10. Without
`min_likelihood`, it returns a match of likelihood 2 or more. A match of
likelihood 2 is the record that you asked for roughly 10 to 30% of the time. So
each call names its `min_likelihood`. Where an app needs accurate data, People
Data Labs advises 6 or more.

The answer keeps the IDs of People Data Labs, the `likelihood`, and each field
that People Data Labs has no data for, as null. `enrich_person` gives the
person in `data`. `enrich_company` gives the fields of the company at the top
of the answer, beside `likelihood`. With `"include_if_matched": True` in
`params`, the answer names in `matched` the inputs that matched the record.

The client merges no record. A match can be another person or company than the
one that the app knows. Before an app writes a match into a record of its own,
it checks the `likelihood` and the `matched` inputs of the answer. Keep a weak
match apart for a person to check.

When People Data Labs finds no match at `min_likelihood` or above, it answers
HTTP 404, and the call raises `PeopleDataLabsError` with the `status_code`
404. People Data Labs charges no credit for it. Each match spends one credit.
With `required` in `params`, People Data Labs counts a record as a match only
when the record holds those fields. A step that runs again after an
interruption sends its request again, and People Data Labs charges for the
match again.

When People Data Labs refuses a request, the client raises
`PeopleDataLabsError`, from `druks.services.people_data_labs`. Its message
names the request, and People Data Labs' status, error type, and message. Its
`status_code` holds the status. People Data Labs refuses a request with missing
or invalid parameters with HTTP 400, and a missing or invalid key with 401.
When the account has no credits left, it refuses each request that would spend
one with 402. See
[Errors & Status Codes](https://docs.peopledatalabs.com/docs/errors).
The client sends each request once, so a 429 of the rate limits raises
`PeopleDataLabsError` too.
