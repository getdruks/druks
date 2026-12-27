---
title: "PostHog"
description: "Connect a personal API key of PostHog to one project, and see what it reaches."
---

Druks has one PostHog service: `posthog`. It acts with one personal API key of
a PostHog user, in one project. It is in an installation when an enabled app
uses it or `[services.posthog]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect a personal API key

The key acts as the user who creates it. So sign in to PostHog as the user that
your apps act as.

1. Open the
   [Personal API keys](https://us.posthog.com/settings/user-api-keys) section
   of your account settings, and click **+ Create a personal API Key**. On EU
   Cloud, open the same page on `eu.posthog.com`.
2. Give the key a label, such as `Druks`. Limit the key to the project that
   your apps read, and give it only the scopes `project:read`, `insight:read`
   and `query:read`. See
   [Personal API keys](https://posthog.com/docs/api/personal-api-keys) and
   [API scopes](https://posthog.com/docs/api/scopes).
3. Copy the key. PostHog shows it only once.
4. Find the API host and the project ID in the address of the project in your
   browser. In `https://us.posthog.com/project/12345/insights`, the API host is
   `us.posthog.com` and the project ID is `12345`. See
   [Finding your IDs](https://posthog.com/docs/api/state-dependent-requests#finding-your-ids).
5. Paste the API host, the project ID, and the key as the API key on the
   PostHog card in **Settings → Connections**.

The API host is `us.posthog.com` for US Cloud, `eu.posthog.com` for EU Cloud,
or the host of a PostHog that you run yourself. The card takes only the name of
the host, with no `https://`, path or port. Each call of Druks goes to
`https://<API host>/api/projects/<project ID>/`. Druks checks the key with
`GET /api/projects/<project ID>/`, which needs `project:read`, and the page of
the service shows the name of the project. PostHog refuses a key that does not
reach the project, or that does not have the scope, with HTTP 403.

The card takes a personal API key. The project token, which PostHog's snippet
sends with events, does not work: PostHog refuses it with HTTP 401. When the
user rolls the key in PostHog, the old key stops working. Then paste the new key
on the card.

## What the personal API key permits

The key acts as its user, with only the scopes of the key, in the projects that
the key reaches. With the scopes above, it reads the project and its settings,
reads the insights of the project, and runs queries on the data of the project.
It changes nothing. Druks cannot narrow the key for an app, a step, or a
request, so `posthog` gives no names for `access`. Give the key only the
project and the scopes that your apps need.

A step of an App file that lists `posthog.api_key` in `secrets` holds the
whole reach of the key. The secrets proxy puts in the key only on requests to
the API host of the card, so the key never enters the box. The box also holds
the API host in `POSTHOG_API_HOST` and the project ID in `POSTHOG_PROJECT_ID`.
The step sends the key as `-H "Authorization: Bearer $POSTHOG_API_KEY"`.

## PostHog in a Python app

`Posthog.get_client()`, from `druks.services.posthog`, gives the client of the
key, in the project of the card. It makes these calls of the
[PostHog API](https://posthog.com/docs/api).

- `get_project()` returns only `id`, `name` and `timezone`. The client keeps
  project tokens and secrets out of the result.
- `list_insights(params=None)`:
  [the insights of the project](https://posthog.com/docs/api/insights). `params`
  holds PostHog's query parameters, such as `{"saved": True, "basic": True}`.
  The call reads each page of the list, and returns the insights in order.
- `query(query, *, refresh="blocking")`:
  [runs a query](https://posthog.com/docs/api/queries), such as
  `{"kind": "HogQLQuery", "query": "select event, count() from events where timestamp > now() - interval 1 day group by event limit 10"}`
- `get_query_status(query_id)`: the status of an asynchronous query, with
  PostHog's answer to the query in `results` when the query is `complete`

A query names its own time range and its own `LIMIT`. Without a `LIMIT`,
PostHog gives at most 100 rows. With one, it gives at most 50,000. The answer
to a `HogQLQuery` holds its `columns`, their `types`, and its rows in
`results`, with a null as `None`. A personal API key cannot use `OFFSET` in a
query: PostHog refuses it with HTTP 400. To read the next rows, filter on
`timestamp`. See
[keyset pagination](https://posthog.com/docs/api/queries#7-use-keyset-pagination-instead-of-offset).

`refresh` is PostHog's mode of execution. With `"blocking"`, the call returns
the answer to the query. PostHog runs a query for at most 10 seconds, after up
to 30 seconds in the queue of the project, so the client waits up to 60
seconds. With `"async"`, PostHog can answer with a `query_status` that is not
`complete`. Then read it with `get_query_status` and its `id` in a step, and
[sleep](/writing-an-app#wait-on-an-event) between two reads, until it is
`complete`. A query that failed raises `PosthogError`.

A query that runs again reads the data again. PostHog limits the requests to
`/query/`, and each query of a personal API key reads from the
[hourly read budget](https://posthog.com/docs/api/queries#hourly-read-budget)
of the project. When the budget is spent, PostHog refuses a query with HTTP 429
and the code `api_queries_budget_exceeded`. See
[Rate limiting](https://posthog.com/docs/api#rate-limiting).

When PostHog refuses a request, the client raises `PosthogError`, from
`druks.services.posthog`. Its message names the request, PostHog's status, and
PostHog's error code and detail, such as `permission_denied` for a scope that
the key does not have. For a failed asynchronous query, the message holds
PostHog's error message of the query. The client sends each request once, so a
429 raises `PosthogError` too.
