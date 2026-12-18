---
title: "Atlassian"
description: "Connect a scoped Atlassian API token to Confluence, see what it permits, and see what Jira tells agents."
---

This page describes the Atlassian service `confluence`, and
[what `jira` tells agents](#what-jira-tells-agents). `confluence` acts as one Atlassian
account, with an API token with scopes of the account, on one Confluence Cloud
site, through Atlassian's API gateway at `api.atlassian.com`. It is
in an installation when an enabled app uses it or `[services.confluence]` in
`druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect an API token

1. Sign in to Atlassian as the account that Druks acts as. In
   [API tokens](https://id.atlassian.com/manage-profile/security/api-tokens),
   select **Create API token with scopes**. Give the token a name and an
   expiry date, choose the app **Confluence**, and select the scopes in
   [What the API token permits](#what-the-api-token-permits). See
   [Scoped API tokens in Confluence Cloud](https://support.atlassian.com/confluence/kb/scoped-api-tokens-in-confluence-cloud/).
2. Copy the token. Atlassian does not show it again.
3. Find the cloud ID of the site. Open
   `https://<site>.atlassian.net/_edge/tenant_info` in a browser, such as
   `https://acme.atlassian.net/_edge/tenant_info` for
   `https://acme.atlassian.net`, and copy the value of `cloudId`.
4. On the Confluence card in **Settings → Connections → Services**, enter the
   cloud ID and the email of the account. Paste the token as the API key.

Druks checks the cloud ID, the email and the token with
[`GET /wiki/api/v2/spaces`](https://developer.atlassian.com/cloud/confluence/rest/v2/api-group-space/#api-spaces-get)
at `https://api.atlassian.com/ex/confluence/<cloud ID>`. Atlassian takes a token
with scopes only there, not at the address of the site. When the token
expires, Atlassian refuses each call with HTTP 401 until you paste a new token
on the card.

## What the API token permits

The token reaches what its scopes permit, within the permissions of its
account. The calls of the client need these scopes:

| Scope | Calls |
| --- | --- |
| `read:space:confluence` | `list_spaces` |
| `read:page:confluence` | `list_pages`, `get_page` |
| `write:page:confluence` | `create_page`, `update_page` |

Druks cannot narrow the token for an app, a step, or a request, so `confluence`
gives no names for `access`.

Confluence answers HTTP 404 for a page that the account cannot view, and for a
page that does not exist. See
[Get page by id](https://developer.atlassian.com/cloud/confluence/rest/v2/api-group-page/#api-pages-id-get).

A step of an App file that lists `confluence.api_key` in `secrets` holds the
whole reach of the token. The secrets proxy puts in the token only on requests
to `api.atlassian.com`, so the token never enters the box. The box holds the
cloud ID in `CONFLUENCE_CLOUD_ID` and the email in `CONFLUENCE_EMAIL`. The
step sends the token as the Basic password, as
`-u "$CONFLUENCE_EMAIL:$CONFLUENCE_API_KEY"`, to
`https://api.atlassian.com/ex/confluence/$CONFLUENCE_CLOUD_ID/wiki/api/v2/...`,
and the proxy sends `Basic` of the card's email and the real token.

## Confluence in a Python app

`Confluence.get_client()`, from `druks.services.confluence`, gives the client of
the token. Its calls use Confluence's REST API v2 through the gateway, and
return Confluence's answer as it is:

- `list_spaces(params=None)`: the spaces, with
  [`GET /wiki/api/v2/spaces`](https://developer.atlassian.com/cloud/confluence/rest/v2/api-group-space/#api-spaces-get)
- `list_pages(params=None)`: the pages, with
  [`GET /wiki/api/v2/pages`](https://developer.atlassian.com/cloud/confluence/rest/v2/api-group-page/#api-pages-get)
- `get_page(page_id, body_format="storage")`: a page and its body, with
  [`GET /wiki/api/v2/pages/{id}`](https://developer.atlassian.com/cloud/confluence/rest/v2/api-group-page/#api-pages-id-get)
- `create_page(space_id, title, body, parent_id="", representation="storage")`:
  a new page, with
  [`POST /wiki/api/v2/pages`](https://developer.atlassian.com/cloud/confluence/rest/v2/api-group-page/#api-pages-post)
- `update_page(page_id, title, body, version, representation="storage")`: a new
  version of a page, with
  [`PUT /wiki/api/v2/pages/{id}`](https://developer.atlassian.com/cloud/confluence/rest/v2/api-group-page/#api-pages-id-put)

`params` holds Confluence's query parameters, such as `space-id` and `title`.
A list returns the results of each of its parts. Confluence names the next part
in the `Link` header of each answer. The client sends only the cursor of that
link, and only to the gateway.

`body_format` and `representation` name Confluence's format of the body. Both
are `storage` unless you name another. `version` is the number of the new
version: the number of the current version plus one, as Confluence asks.
`get_page` gives the current number in `version.number`.

Confluence takes no idempotency key. A step that runs again after an
interruption sends its call again. `create_page` sends the page again, and
`update_page` sends the same version again.

When Confluence refuses a request, the client raises `ConfluenceError`, from
`druks.services.confluence`. Its message names the request, Confluence's
status, and the code and title of each error that Confluence gives, such as
`NOT_FOUND` with HTTP 404. The client sends each request once.

## What Jira tells agents

[Ticketing integrations](/configuration#ticketing-integrations) describes how
to connect `jira`. When the sandbox of an agent call reaches Jira with the
card's login, Druks reads the projects that the card's account can browse, with
[`GET /rest/api/3/project/search`](https://developer.atlassian.com/cloud/jira/platform/rest/v3/api-group-projects/#api-rest-api-3-project-search-get).
Then it reads the statuses of the issue types of each project, with
[`GET /rest/api/3/project/{projectIdOrKey}/statuses`](https://developer.atlassian.com/cloud/jira/platform/rest/v3/api-group-projects/#api-rest-api-3-project-projectidorkey-statuses-get).
Both need the *Browse projects* permission of the project. A token with
[scopes](https://developer.atlassian.com/cloud/jira/platform/scopes-for-oauth-2-3LO-and-forge-apps/)
needs `read:jira-work`, or the granular scopes that each of the two pages names.
Jira has no read of the statuses of many projects that this permission allows,
so Druks sends one request for each project, all at once. Each connect, read,
write, or wait for a connection takes at most 10 seconds.

Druks reads at most 20 projects. When the account can browse more, the read
fails. When the read fails, or one of its requests fails, the call gets the
facts that Druks read before, with the time that it read them. When Druks has
no facts from before, the call gets none about Jira's projects.

A person who connects their own Atlassian grant uses it at Atlassian's MCP
server. Druks cannot read Jira's REST API with that grant, so the calls of that
person get no facts about Jira's projects.
