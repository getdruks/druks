---
title: "Apollo"
description: "Connect an Apollo API key to find and enrich business contacts, and see what it reaches and what it spends."
---

Druks has one Apollo service: `apollo`. It acts with one API key of your Apollo
workspace. It is in an installation when an enabled app uses it or
`[services.apollo]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect an API key

1. In Apollo, open **Settings** → **Integrations** →
   [**API Keys**](https://developer.apollo.io/#/keys), and click
   **Create new key**.
2. Name the key. Leave **Set as master key** off, and select only the
   endpoints that your apps call:
   - `api/v1/users/api_profile`. Druks checks the key with it, so each key
     needs it.
   - `api/v1/mixed_people/api_search` for `search_people`
   - `api/v1/mixed_companies/search` for `search_organizations`
   - `api/v1/people/match` for `enrich_person`
   - `api/v1/organizations/enrich` for `enrich_organization`
3. Choose **Private** as the integration type, and click **Create API key**.
4. Copy the key. Paste it as the API key on the Apollo card in
   **Settings → Connections → Services**.

Druks checks the key with
[`GET /api/v1/users/api_profile`](https://docs.apollo.io/reference/get-current-user-profile),
and the card shows the email of the user that the key acts as.

## What the API key permits

An Apollo API key belongs to the workspace, not to the person who created it.
Each request of the key acts as the longest-standing active admin of the
workspace. See [Authentication](https://docs.apollo.io/reference/authentication).

A scoped key calls only the endpoints that it names. Apollo refuses another
endpoint with HTTP 403. A master key calls each endpoint of the Apollo API, and
can take each action that the account allows. The four calls of the client
need no master key, so give Druks a scoped key. See
[Create an API Key](https://docs.apollo.io/docs/create-api-key). Druks cannot
narrow the key further for an app, a step, or a request. So `apollo` gives no
names for `access`.

Apollo also refuses an endpoint with HTTP 403 when the plan of the workspace
does not include it. On a free plan, Apollo gives the four endpoints only to an
account with a work email address. Apollo limits the requests to each
endpoint for each team, in a minute, an hour, and a day. Each key of the
workspace shares those limits. See
[Rate Limits](https://docs.apollo.io/reference/rate-limits).

People Search spends no credits. Company Search spends one credit for each
page. Company Enrichment spends one credit for each company. People Enrichment
spends credits only when Apollo finds data. See
[API Pricing and Credits](https://docs.apollo.io/docs/api-pricing).

A step of an App file that lists `apollo.api_key` in `secrets` holds the whole
reach of the key. The secrets proxy puts in the key only on requests to
`api.apollo.io`, so the key never enters the box. The step sends the key in the
`x-api-key` header, as `-H "x-api-key: $APOLLO_API_KEY"`.

## Apollo in a Python app

`Apollo.get_client()`, from `druks.services.apollo`, gives the client of the
key. It makes these calls of the
[Apollo API](https://docs.apollo.io/reference/apollo-api). Each call sends
Apollo's parameters as they are, with the names that Apollo's reference gives
them, such as `person_titles[]`. Each call returns Apollo's answer:

- `search_people(filters, *, per_page, page=1)`:
  [People Search](https://docs.apollo.io/reference/people-api-search)
- `search_organizations(filters, *, per_page, page=1)`:
  [Company Search](https://docs.apollo.io/reference/organization-search)
- `enrich_person(identifiers, *, reveal_personal_emails)`:
  [People Enrichment](https://docs.apollo.io/reference/people-enrichment)
- `enrich_organization(identifiers)`:
  [Company Enrichment](https://docs.apollo.io/reference/organization-enrichment)

A search returns one page, with at most `per_page` records, up to 100. The
client never reads the next page by itself. Ask for it with `page`. Apollo
gives at most 500 pages of one search, so add filters to narrow a large
search. People Search gives no email and no phone number. It gives the `id` of
each person, which `enrich_person` takes as `{"id": person["id"]}`.

The client never enriches the results of a search by itself. An app enriches
the one person or company that it chose, with the identifiers that it names,
such as an `id`, an `email`, or a `domain`. The answer of `enrich_person` holds
the `person` with its Apollo `id` and its `match_confidence`: `high`, `medium`,
`low`, or `none`. With a name and no domain or email, Apollo can answer with no
enriched person. Read `match_confidence` before an app uses the person.

`enrich_person` always sends `reveal_personal_emails`, so each call says
whether Apollo may give the personal emails of the person. Apollo gives no
personal email of a person in a region that GDPR covers. The client accepts
only match fields in `identifiers`. It rejects phone and waterfall enrichment
options before it sends the request. These options can cost extra credits.

A step that runs again after an interruption sends its request again, and
Apollo can charge credits for it again.

When Apollo refuses a request, the client raises `ApolloError`, from
`druks.services.apollo`. Its message names the request, and Apollo's status,
error code, and message. Its `status_code` and `code` hold the status and the
`code` of Apollo's `error_details`, such as
`AUTH.AUTHORIZATION.ENDPOINT_ACCESS_DENIED` for an endpoint that the key does
not name. `code` is empty for an error that Apollo has not moved to
`error_details`. See [Error Codes](https://docs.apollo.io/reference/error-codes).
The client sends each request once, so a 429 raises `ApolloError` too. Its
`code` tells a rate limit of the team, `USAGE.RATE_LIMIT.API_RATE_LIMIT_EXCEEDED`,
from a refusal under load across Apollo, `USAGE.RATE_LIMIT.PLATFORM_RATE_LIMIT`.
