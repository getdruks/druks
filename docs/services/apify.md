---
title: "Apify"
description: "Connect an Apify API token, and see what it reaches."
---

Druks has one Apify service: `apify`. It acts with one API token of your Apify
account. It is in an installation when an enabled app uses it or
`[services.apify]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect an API token

Create the token in Apify Console, as
[API tokens with limited permissions](https://docs.apify.com/account/api-tokens/limited-permissions)
describes:

1. Go to
   [**Settings → API & Integrations**](https://console.apify.com/settings/integrations),
   and select **Create a new token**.
2. In **Expiration**, choose **No expiration**. Apify sets 90 days by default.
   If you keep an expiration, paste a new token on the card before the old
   token expires.
3. Turn on **Limit token permissions**. Under **Resource-specific
   permissions**, add each Actor that your apps run, and give it the **Run**
   permission.
4. Turn on **Allow this token to access default run storages**. The token then
   reads the dataset of each run that it starts.
5. Under **Running Actors**, select **Restricted access**.
6. Select **Create**, and copy the token. Apify Console shows it only once.
   Paste it as the API key on the Apify card in **Settings → Connections →
   Services**.

Druks checks the token with
[`GET /v2/users/me`](https://docs.apify.com/api/v2/users-me-get), and the card
shows the username of the account when Apify gives it.

## What the API token permits

A token without limited permissions reaches all the data of the account. A
token with limited permissions reaches only what its permissions name. With the
steps above, it runs the Actors that you added, and reads and writes the
default storages of the runs that it starts. Add the account-level **Run**
permission on Actors only when an app chooses its Actor as it runs. That token
runs each Actor of the account and of Apify Store.

Druks cannot narrow the token for an app, a step, or a request, because Apify
gives no token with less. So `apify` gives no names for `access`.

Apify gives each run that the token starts a token of its own. With
**Restricted access**, that token reaches only what the API token reaches. With
**Full access**, the default, it reaches all the data of the account. Some
Actors need more than a restricted run gets, and fail with
`insufficient permissions` in their log. See
[Run Actors with restricted access](https://docs.apify.com/actors/running/restricted-access).

Each run spends the usage of the account. When a run goes over a limit of the
plan, such as the memory of all the runs of the account, Apify refuses it with
HTTP 402. See [Limits](https://docs.apify.com/platform/limits). The query
parameter `maxTotalChargeUsd` of `start_run` sets the most that one run can
cost.

A step of an App file that lists `apify.api_key` in `secrets` holds the whole
reach of the token. The secrets proxy puts in the token only on requests to
`api.apify.com`, so the token never enters the box.

## Apify in a Python app

`Apify.get_client()`, from `druks.services.apify`, gives the client of the
token. It makes these calls of the
[Apify API](https://docs.apify.com/api/v2). Each call sends Apify's JSON as it
is, and returns Apify's answer:

- `start_run(actor_id, run_input, params=None)`:
  [Run Actor](https://docs.apify.com/api/v2/actors-runs-post). It returns the
  run at once, and does not wait for it to finish. `actor_id` is the id of the
  Actor, or its name, such as `apify/website-content-crawler`. `params` holds
  Apify's query parameters, such as `build`, `timeout`, `memory`, and
  `maxTotalChargeUsd`.
- `get_run(run_id)`:
  [Get Actor run](https://docs.apify.com/api/v2/actor-run-get)
- `abort_run(run_id)`:
  [Abort Actor run](https://docs.apify.com/api/v2/actor-run-abort-post)
- `list_dataset_items(dataset_id, params=None)`:
  [Get dataset items](https://docs.apify.com/api/v2/dataset-items-get). It
  returns one page: `items`, the items as Apify gives them, and `total`, the
  number of items in the dataset. `params` holds Apify's query parameters, such
  as `offset` and `limit`. Without a `limit`, Apify gives each item of the
  dataset. Most Actors put their results in the dataset `defaultDatasetId` of
  the run.

A run goes on after `start_run` returns. To wait for it, read it with `get_run`
in a step, and [sleep](/writing-an-app#wait-on-an-event) between two reads,
until its status is final. See the
[lifecycle of a run](https://docs.apify.com/platform/actors/running/runs-and-builds#lifecycle).

Apify takes no idempotency key for a run. A workflow that resumes after the
step that started the run gets the run of that step, with its id, and starts no
other run. A step that stops after Apify starts the run, but before the step
ends, runs again and starts a second run. So start the run in a step of its
own, and do not set `retries` on it.

When Apify refuses a request, the client raises `ApifyError`, from
`druks.services.apify`. Its message names the request, and Apify's status,
error type, and message. The client sends each request once, so a 429 of the
[rate limits](https://docs.apify.com/api/v2#rate-limiting) raises `ApifyError`
too. After a 401, paste the current API token on the card.
