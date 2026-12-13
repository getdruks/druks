---
title: "Pipedrive"
description: "Connect an API token of Pipedrive, and see what it reaches."
---

Druks has one Pipedrive service: `pipedrive`. It acts with the API token of one
user of your Pipedrive company. It is in an installation when an enabled app
uses it or `[services.pipedrive]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect an API token

A user has an API token of their own in each company that they are in. Druks
acts as the user whose token you paste.

1. Sign in to Pipedrive as the user whose access your apps need.
2. Click the name of the account at the top right, then **Company settings** →
   **Personal preferences** → **API**, and copy the API token. See
   [How to find the API token](https://pipedrive.readme.io/docs/how-to-find-the-api-token).
3. Find the company domain: the name before `.pipedrive.com` in the address of
   your company in Pipedrive, such as `acme` for `https://acme.pipedrive.com`.
   See
   [How to get the company domain](https://pipedrive.readme.io/docs/how-to-get-the-company-domain).
4. Paste the company domain, and the API token as the API key, on the Pipedrive
   card in **Settings → Connections → Services**.

The card takes only the name, with no dot and no slash. Each call of Druks goes
to `https://<company domain>.pipedrive.com`, as Pipedrive
[asks](https://pipedrive.readme.io/docs/core-api-concepts-requests). Druks
checks the token there with
[`GET /api/v1/users/me`](https://developers.pipedrive.com/docs/api/v1/Users#getCurrentUser),
which has no version 2. Pipedrive names the company domain of the token in its
answer, and the card refuses a token of another company. The card shows the
name of the company and the email of the user.

A user has one active API token. When the user changes the token in Pipedrive,
the old token stops working, and each call raises `PipedriveError` with HTTP
401. Then paste the new token on the card.

## What the API token permits

The token acts as its user in one company. Pipedrive's
[authentication guide](https://pipedrive.readme.io/docs/core-api-concepts-authentication)
says that it gives access to all of the user's data. Druks cannot narrow it for
an app, a step, or a request, because Pipedrive gives no token with less. So
`pipedrive` gives no names for `access`. Paste the token of a user who sees and
changes only what your apps need.

A step of an App file that lists `pipedrive.api_key` in `secrets` holds the
whole reach of the token. Each company has a host of its own, so the secrets
proxy puts in the token only on requests to the company domain of the card
under `pipedrive.com`, such as `acme.pipedrive.com`. The token never enters the
box. The box also holds the company domain in `PIPEDRIVE_COMPANY_DOMAIN`. The
step sends the token in the `x-api-token` header, as
`-H "x-api-token: $PIPEDRIVE_API_KEY"`.

## Pipedrive in a Python app

`Pipedrive.get_client()`, from `druks.services.pipedrive`, gives the client of
the token. It makes these calls of
[version 2 of the Pipedrive API](https://pipedrive.readme.io/docs/pipedrive-api-v2)
at the company domain. Each call sends Pipedrive's JSON as it is, and returns
the `data` of Pipedrive's answer:

- `search_persons(term, params=None)`:
  [Search persons](https://developers.pipedrive.com/docs/api/v1/Persons#searchPersons)
- `search_organizations(term, params=None)`:
  [Search organizations](https://developers.pipedrive.com/docs/api/v1/Organizations#searchOrganization)
- `get_person(person_id)`:
  [Get details of a person](https://developers.pipedrive.com/docs/api/v1/Persons#getPerson)
- `get_organization(organization_id)`:
  [Get details of an organization](https://developers.pipedrive.com/docs/api/v1/Organizations#getOrganization)
- `create_deal(body)`:
  [Add a new deal](https://developers.pipedrive.com/docs/api/v1/Deals#addDeal)
- `update_deal(deal_id, body)`:
  [Update a deal](https://developers.pipedrive.com/docs/api/v1/Deals#updateDeal)
- `create_activity(body)`:
  [Add a new activity](https://developers.pipedrive.com/docs/api/v1/Activities#addActivity)

`params` of a search holds Pipedrive's other parameters, such as
`{"fields": "email", "exact_match": True}`. A search reads each page of 100
items, and returns them in order. Each item holds the record that the search
found as `item`, and its `result_score`.

An activity takes its deal as `deal_id`, and its person as a participant with
`primary`, such as `"participants": [{"person_id": 101, "primary": True}]`.

Pipedrive takes no idempotency key. A create that runs again makes a second
deal or a second activity. So create a deal or an activity in a step of its own
with no `retries`. When the step gets no answer, the deal or the activity can
be in Pipedrive. An update that runs again sets the same values.

When Pipedrive refuses a request, the client raises `PipedriveError`, from
`druks.services.pipedrive`. Its message names the request, and Pipedrive's
status and error. Pipedrive refuses a call with HTTP 403 when the user may not
make it. The client sends each request once, so a 429 of the
[rate limits](https://pipedrive.readme.io/docs/core-api-concepts-rate-limiting)
raises `PipedriveError` too. A search allows 10 requests in 2 seconds. A client
that goes on after a 429 gets HTTP 403, with a page of Cloudflare.
