---
title: "Intercom"
---

## Connect an Intercom app

**Druks sends requests to `api.intercom.io` in the US.** For a European or Australian workspace, check [regional routing](https://developers.intercom.com/docs/build-an-integration/learn-more/rest-apis) before connecting.

1. In [Developer Hub](https://app.intercom.com/a/apps/_/developer-hub), select **Your apps → New app**. Name the app and choose your workspace.
2. In **Authentication**, grant only the permissions you need.
   - **Read one admin** to verify the token
   - **Read conversations** for `search_conversations` and `get_conversation`
   - **Read one user and one company** for `get_contact`
   - **Write conversations** for replies and notes with `reply`
3. Paste the token as the API key in **Settings → Connections → Intercom**. Druks calls [`GET /me`](https://developers.intercom.com/docs/references/rest-api/api.intercom.io/admins/identifyadmin). Check the workspace name and region.

## Region and access

The token can access conversations visible to the teammate who installed the app or last regenerated the token.
Other conversations do not appear in searches. Direct requests return HTTP 403 `token_unauthorized`.

[Intercom client](/clients/intercom)
