---
title: "Notion"
---

Open **Settings → Connections → Notion**. If you see **Your account**, [sign in](#sign-in-to-notion). An admin chooses the connection for everyone.

- [Public](#connect-a-public-connection) — Each person chooses their workspace and pages.
- [Internal](#connect-an-internal-connection) — A workspace owner shares pages through one team token.

**Check your [workflow steps](/recipes/notion-read-a-page) before switching.** Enabling personal sign-ins deletes the shared token. Saving a shared token signs everyone out of Notion.

## Connect a public connection

1. Select **Connect** or **Change**, then **Let each person sign in instead**.
2. In [Notion’s developer portal](https://app.notion.com/developers/connections), create a public **OAuth** connection for any workspace.
3. Append `/api/oauth/callback` to [`urls.endpoint`](/operate/network) for the redirect URL, for example `https://druks.example/api/oauth/callback`.
4. Grant **Read content** and **User information with email addresses**.
5. Paste the client ID and secret into Druks. Select **Save**.

## Sign in to Notion

1. Select **Connect** under **Your account**.
2. Choose your workspace and pages. Select **Allow access**.
3. Check your name and workspace in Druks. Allow the apps and workflows that need this sign-in.

To add pages, use **Connect another account** with the same workspace. Each workspace has a separate sign-in. Chat uses the sign-in shown on the card and cannot use a shared token.

## Connect an internal connection

**Sharing a page includes its children.** Avoid personal access tokens, which expose every page their owner can open.

1. As a workspace owner, create an internal **API token** connection in [Notion’s developer portal](https://app.notion.com/developers/connections). Grant **Read content** under **Configuration**.
2. On each page or database, select **••• → Add connections** and choose the connection.
3. If switching, select **Use an API key instead** on the Notion card. Paste the token, save and check the workspace name. Replace a time-limited token before it expires.

## Access

Grant **Update content** for edits and **Insert content** for new pages or blocks. `access: [notion]` gives all granted permissions on selected pages.

For scripts, the proxy supplies `notion.api_key` only to `api.notion.com`. Send the `Notion-Version` header yourself.

## Examples and client

- [Import a list of pages](/recipes/notion-list-pages)
- [Read a page](/recipes/notion-read-a-page)
- [Watch new pages](/recipes/notion-watch-new-pages)
- [Watch page edits](/recipes/notion-watch-page-edits)
- [Notion client](/clients/notion)
