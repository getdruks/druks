---
title: "Browserbase"
description: "Connect the API key of a Browserbase project to run browsers in the cloud, and see what the key reaches."
---

Druks has one Browserbase service: `browserbase`. It acts with the API key of
one Browserbase project. It is in an installation when an enabled app uses it
or `[services.browserbase]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect an API key

Each Browserbase project has one API key, and each request of the key acts in
that project. To keep the sessions of your apps apart from other work, an
admin of your Browserbase organization makes a project for them. A member with
the role Admin or Contributor can copy the key. See
[Roles](https://docs.browserbase.com/account/team/roles).

1. In Browserbase, open the [Settings](https://www.browserbase.com/settings)
   of the project that your apps use.
2. Copy the API key.
3. Paste it as the API key on the Browserbase card in **Settings → Connections
   → Services**.

Druks checks the key with
[`GET /v1/projects`](https://docs.browserbase.com/reference/api/list-projects),
and the card shows the name of the project of the key. The card takes no
project ID, because Browserbase finds the project from the key.

Browserbase keeps a key until an admin regenerates it. Browserbase then
refuses the old key with HTTP 401. Paste the new key on the card.

## What the API key permits

The key acts on the whole project. It starts, reads, and releases each session
of the project, and it makes contexts, which keep the logins of a browser. A
project has no other key, so Druks cannot narrow the key for an app, a step,
or a request, and `browserbase` gives no names for `access`. Give your apps a
project of their own.

The plan of the organization limits the sessions that run at once, and the
sessions that start in one minute. Browserbase refuses a session over a limit
with HTTP 429. See
[Concurrency](https://docs.browserbase.com/optimizations/concurrency/overview).

A step of an App file that lists `browserbase.api_key` in `secrets` holds the
whole reach of the key. The secrets proxy puts in the key only on requests to
`api.browserbase.com`, so the key never enters the box. The step sends the key
in the `x-bb-api-key` header, as `-H "x-bb-api-key: $BROWSERBASE_API_KEY"`.
The proxy puts the key only in a request header, so a step uses the key for
the REST API alone. A connect URL that names the key in its query, such as
`wss://connect.browserbase.com?apiKey=...`, gets the placeholder and not the
key.

## Browserbase in a Python app

`Browserbase.get_client()`, from `druks.services.browserbase`, gives the client
of the key. It makes these calls of the
[Browserbase API](https://docs.browserbase.com/reference/api/overview). Each
call sends Browserbase's JSON as it is, and returns Browserbase's answer:

- `create_session(options=None, *, timeout)`:
  [Create a Session](https://docs.browserbase.com/reference/api/create-a-session)
- `get_session(session_id)`:
  [Get a Session](https://docs.browserbase.com/reference/api/get-a-session)
- `get_connect_url(session_id)`: the `connectUrl` of
  [Get a Session](https://docs.browserbase.com/reference/api/get-a-session)
- `release_session(session_id)`:
  [Update a Session](https://docs.browserbase.com/reference/api/update-a-session)
  with the status `REQUEST_RELEASE`
- `create_context(body=None)`:
  [Create a Context](https://docs.browserbase.com/reference/api/create-a-context)

`timeout` is the most seconds that a session runs, from 60 to 21,600. The call
always sends it, so a session that nobody releases ends at a time that its
caller chose, not at the default of the project. `options` are the other
fields of the request, such as `keepAlive` or `region`.

An app drives the browser of a session with Playwright, which comes from the
app's own dependencies. `connect_over_cdp` takes the URL of `get_connect_url`.
Browserbase charges for a session until it ends. Inside the Playwright
block, use `async with client.session(timeout=120) as session`. The client
starts the session and requests its release when the block ends, even if
the connection fails or the task is cancelled. If the work and the release
both fail, the caller gets the original error. See
[Manage a browser session](https://docs.browserbase.com/platform/browser/getting-started/manage-browser-session).

Start, use, and release a session in one step. Browserbase documents no
idempotency key, so a step that runs again starts a second session. The first
session ends when its client disconnects, or at its `timeout`.

A context keeps the logins of a browser from one session to the next, until
someone deletes it. See
[Contexts](https://docs.browserbase.com/platform/browser/core-features/contexts).
A `create_context` that runs again makes a second context, unless its `body`
names it: Browserbase keeps the name of each context unique in the project.

When Browserbase refuses a request, the client raises `BrowserbaseError`, from
`druks.services.browserbase`. Its message names the request, and Browserbase's
status and the body of its answer. See
[Errors](https://docs.browserbase.com/reference/api/overview). The client sends
each request once, so a 429 of the limits of the plan raises `BrowserbaseError`
too.

## Connect URLs

The connect URL of a session drives its browser until the session ends, with
each login of its context. Druks records what each step returns. So:

- `create_session`, `get_session`, and `release_session` omit `connectUrl`,
  `seleniumRemoteUrl`, and `signingKey` from the session data.
- Use the URL of `get_connect_url` in the step that reads it. Return the id of
  the session from the step, not the URL. Do not log the URL, and do not put
  it in a prompt.

`get_connect_url` raises `BrowserbaseError` for a session that ended:
`COMPLETED`, `TIMED_OUT`, or `ERROR`. Browserbase never changes the status of
such a session. Create a new session.
