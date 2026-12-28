---
title: "ClickUp"
---

## Connect a personal API token

Choose a ClickUp account with access only to the spaces and lists your apps need.

1. Sign in to ClickUp as that user. Click the avatar in the upper-right
   corner, then **Settings**. In the sidebar, click **Apps**.
2. Under **API Token**, click **Generate**, then **Copy**. The token starts
   with `pk_`. See
   [Authentication](https://developer.clickup.com/docs/authentication).
3. Paste the token as the API key on the ClickUp card in
   **Settings → Connections**.

Druks checks the token with
[`GET /api/v2/user`](https://developer.clickup.com/reference/getauthorizeduser). The card shows the account’s username and email address. A personal token
does not expire.

## Access

Personal tokens have no scopes. The token grants the user’s permissions in every workspace they belong to.

[ClickUp client](/clients/clickup)
