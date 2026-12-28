---
title: "Browserbase"
---

## Connect an API key

Use a dedicated project to separate your apps’ browser sessions from other work.
A Browserbase admin creates the project. An [Admin or Contributor](https://docs.browserbase.com/account/team/roles) can copy its key.

1. In Browserbase, open the [Settings](https://www.browserbase.com/settings)
   of the project that your apps use.
2. Copy the API key.
3. Paste it as the API key on the Browserbase card in **Settings → Connections**.

Druks checks the key with
[`GET /v1/projects`](https://docs.browserbase.com/reference/api/list-projects),
and shows the project name. Browserbase identifies the project from the key.
If an admin regenerates the key, replace it on the card to prevent HTTP 401 errors.

## Access

The key can start, read and release any project session. It can also create contexts that store browser logins.

The organization’s plan limits concurrent sessions and starts per minute. For HTTP 429, reduce the number of sessions. See
[Concurrency](https://docs.browserbase.com/optimizations/concurrency/overview).

## Connect URLs

Anyone with the connect URL can control the browser and use its logins until the session ends.
Druks records step results. Keep the URL inside the step.

- `create_session`, `get_session`, and `release_session` omit `connectUrl`,
  `seleniumRemoteUrl`, and `signingKey` from the session data.
- Use the URL of `get_connect_url` in the step that reads it. Return only the session ID. Keep the URL out of logs and prompts.

`get_connect_url` raises `BrowserbaseError` for a session that ended:
`COMPLETED`, `TIMED_OUT`, or `ERROR`. Browserbase never changes the status of
such a session. Create a new session.

[Browserbase client](/clients/browserbase)
