---
title: "Sentry"
description: "Connect an internal integration of Sentry, and see what its token reaches."
---

Druks has one Sentry service: `sentry`. It acts with the token of one internal
integration of your Sentry organization. It is in an installation when an
enabled app uses it or `[services.sentry]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect an internal integration

An owner or a manager of the organization creates the
[internal integration](https://docs.sentry.io/organization/integrations/integration-platform/internal-integration/)
in Sentry. Sentry installs it on the organization.

1. In Sentry, open **Settings → Custom Integrations**, and create an internal
   integration.
2. Under **Permissions**, give it the permissions that your apps need:
   - **Read** on **Organization** for `list_projects`, and for the check of
     the card
   - **Read** on **Issue & Event** for `list_issues`, `get_issue`, and
     `get_event`
   - **Read & Write** on **Issue & Event** for `update_issue` too
3. Save the integration. Copy its token, and paste it as the API key on the
   Sentry card in **Settings → Connections → Services**. The token does not
   expire.

A DSN is not an API key. An SDK sends events to a project with it, and it
reads no issue.

Druks checks the token with
[`GET /api/0/organizations/`](https://docs.sentry.io/api/organizations/list-your-organizations/),
and the card shows the slug of each organization that the token reaches.

## What the API token permits

Each permission of the integration gives its token the
[scopes](https://docs.sentry.io/api/permissions/) of Sentry: **Read** on
**Organization** gives `org:read`, **Read** on **Issue & Event** gives
`event:read`, and **Read & Write** adds `event:write`. The token reaches each
project of the organization, with each scope. Druks cannot narrow it for an
app, a step, or a request, so `sentry` gives no names for `access`. Give the
integration only the permissions that your apps need.

The card also takes a personal token. It acts as the person who made it, and
so it reaches each organization and project that the person can open.

A step of an App file that lists `sentry.api_key` in `secrets` holds the whole
reach of the token. The secrets proxy puts in the token only on requests to
`sentry.io`, so the token never enters the box.

Druks calls Sentry on `sentry.io`, which answers for an organization of each
[data storage location](https://docs.sentry.io/organization/data-storage-location/).
Sentry also answers on the domain of each location, `us.sentry.io` and
`de.sentry.io`, and processes the requests to that domain only in its location.
The proxy puts in no token on requests to them, so a step calls `sentry.io`
too. A self-hosted Sentry is on a host of its own, and `sentry` does not reach
it.

## Sentry in a Python app

`Sentry.get_client()`, from `druks.services.sentry`, gives the client of the
card. It makes these calls of the [Sentry API](https://docs.sentry.io/api/).
Each call names the organization by its slug, sends Sentry's JSON as it is, and
returns Sentry's answer:

- `list_projects(organization)`:
  [List an organization's projects](https://docs.sentry.io/api/organizations/list-an-organizations-projects/)
- `list_issues(organization, params=None)`:
  [List an organization's issues](https://docs.sentry.io/api/events/list-an-organizations-issues/),
  where `params` holds Sentry's query parameters, such as
  `{"project": ["4505"], "query": "is:unresolved"}`
- `get_issue(organization, issue_id)`:
  [Retrieve an issue](https://docs.sentry.io/api/events/retrieve-an-issue/)
- `get_event(organization, issue_id, event_id="recommended")`:
  [Retrieve an issue event](https://docs.sentry.io/api/events/retrieve-an-issue-event/),
  with its stack traces and its metadata as Sentry gives them
- `update_issue(organization, issue_id, body)`:
  [Update an issue](https://docs.sentry.io/api/events/update-an-issue/), such
  as `{"status": "resolved"}`, which returns the issue

`list_projects` and `list_issues` read each page of the list and return its
items in order. Each page is one request, so narrow a search of issues with
`project`, `query`, and `statsPeriod`.

An event holds each frame of its stack traces, so it can be large. A step
keeps what it returns, so return only the part of the event that the run
needs.

The status of an issue is Sentry's. Druks keeps no copy of it, and the state of
a run does not follow it. An update sets the values of its body, so an update
that runs again sets the same values.

When Sentry refuses a request, the client raises `SentryError`, from
`druks.services.sentry`. Its message names the request, Sentry's status, and
Sentry's `detail`, or the field that Sentry refused, such as a status that
Sentry does not know. The client sends each request once, so a 429 of the
[rate limits](https://docs.sentry.io/api/ratelimits/) raises `SentryError` too.
