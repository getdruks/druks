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
2. Under **Permissions**, give it the permissions that your apps and the
   watcher need:
   - **Read** on **Organization** for `list_projects`, `list_new_issues`, the
     [watcher](#start-a-workflow-when-a-new-issue-appears), and the check of
     the card
   - **Read** on **Issue & Event** for `list_issues`, `list_new_issues`,
     `get_issue`, `get_event`, and the watcher
   - **Read & Write** on **Issue & Event** for `update_issue` too
3. Save the integration. Copy its token, and paste it as the API key on the
   Sentry card in **Settings → Connections**. The token does not
   expire.

A DSN is not an API key. An SDK sends events to a project with it, and it
reads no issue.

Druks checks the token with
[`GET /api/0/organizations/`](https://docs.sentry.io/api/organizations/list-your-organizations/),
and the card shows the slug of each organization that the token reaches.

## Start a workflow when a new issue appears

Druks ships the watcher `sentry-new-issues`. A new `druks.toml` from
`druks setup` enables Sentry. On an existing installation, add this table if
no app loads Sentry, then restart Druks.

```toml
[services.sentry]
enabled = true
```

An admin can select the event before anyone connects the Sentry card. To
start runs, [connect an internal integration](#connect-an-internal-integration)
with **Read** on **Organization** and **Read** on **Issue & Event**.

1. As an admin, open **Workflows → New workflow**. Give the workflow a name
   in **Setup**.
2. In **Start → How it starts**, select **When something happens in a service**.
3. Select **Sentry**, then **A new issue appears**.
4. Add a step. For example, ask an agent to read the stack trace of the issue
   and open a ticket.
5. Save the workflow. Without [the app server](/deployment#the-app-server),
   restart Druks.

For each field of `sentry.issue_created` that a step reads, the editor adds an
optional input.

| Field | Value |
| --- | --- |
| `issue_id` | Sentry issue ID |
| `short_id` | Short ID of the issue, such as `WEB-1A` |
| `title` | Title of the issue |
| `culprit` | Where the issue happens, such as a function or a route, or null |
| `level` | Level of the issue, such as `error` or `warning` |
| `project` | Slug of the project of the issue |
| `url` | Link to the issue in Sentry |
| `first_seen` | Time of the first event of the issue, as Sentry gives it |

Each new issue of each project that the token reaches starts a run. To start a
run only for errors, or only for one project, read `event.level` or
`event.project` in `when` in the **YAML** tab.

```yaml
runs:
  onEvent:
    sentry.issue_created:
      when: "{{ event.level == 'error' and event.project == 'web' }}"
```

Druks polls Sentry every five minutes with the token of the card, while a
workflow, an app or a Python subscriber takes the event. Each poll is one run
on the card, as the default account. With no saved position, the first poll
records the current time and publishes nothing. Each later poll reads the
issues of each organization that the token reaches. It publishes
`sentry.issue_created` for up to 50 new issues, oldest first. Each later poll
publishes up to 50 more. An issue is new once, when Sentry first sees it. A new
event of a known issue publishes nothing. An issue that comes back after a
person resolved it publishes nothing too.

Sentry can list an issue some time after its first event. So each poll looks
again at the issues first seen up to one hour before the newest issue that
Druks published, but not before the first poll. When Sentry lists an issue with
a first seen time before that, Druks does not publish it.

Each poll reads every page of the issues first seen from that time on, newest
first, before it publishes an issue. The limit of 50 issues does not limit the
pages that a poll reads. After a long break, or after a burst of thousands of
issues, the poll can need more than 60 seconds. It then fails with the old
position, and each later poll can fail the same way. To start again from the
current time, replace the watcher with a local Watcher file of another name, as
[A Watcher file](/manifest-files#a-watcher-file) says.

For the retries of a poll, its time limit, and what a failed poll keeps, see
[A watcher that calls a client](/manifest-files#a-watcher-that-calls-a-client).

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
Each call on an organization names it by its slug, sends Sentry's JSON as it
is, and returns Sentry's answer:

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

`list_new_issues(position, *, project=None)` is the call of the
[watcher](#start-a-workflow-when-a-new-issue-appears). It reads each
organization that the token reaches, and returns the next position and the new
issues, each with the fields of `sentry.issue_created`. `project` is the slug
of a project, and keeps its issues. When no issue of that project waits for the
next poll, the hour that the next poll looks again counts back from the newest
issue of any project. So the other projects do not make each poll read more
pages, but Sentry has less time to list a late issue of that project. Without a
position, it returns the position of now and no issue.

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
