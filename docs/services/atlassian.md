---
title: "Confluence"
---

## Connect an API token

1. Sign in to Atlassian as the account that Druks acts as. In
   [API tokens](https://id.atlassian.com/manage-profile/security/api-tokens),
   select **Create API token with scopes**. Give the token a name and an
   expiry date, choose **Confluence**, and add `read:space:confluence` for the connection check. Add the other [scopes](#access) your apps need. See
   [Scoped API tokens in Confluence Cloud](https://support.atlassian.com/confluence/kb/scoped-api-tokens-in-confluence-cloud/).
2. Copy the token. Atlassian does not show it again.
3. Find the cloud ID of the site. Open
   `https://<site>.atlassian.net/_edge/tenant_info` in a browser, such as
   `https://acme.atlassian.net/_edge/tenant_info` for
   `https://acme.atlassian.net`, and copy the value of `cloudId`.
4. On the Confluence card in **Settings → Connections**, enter the
   cloud ID and the email of the account. Paste the token as the API key.

Druks checks the cloud ID, the email and the token with
[`GET /wiki/api/v2/spaces`](https://developer.atlassian.com/cloud/confluence/rest/v2/api-group-space/#api-spaces-get)
at `https://api.atlassian.com/ex/confluence/<cloud ID>`. Use this URL for scoped tokens.
If the token expires, replace it on the card to resolve HTTP 401 errors.

## Access

The token reaches what its scopes permit, within the permissions of its
account. The calls of the client need these scopes:

| Scope | Calls |
| --- | --- |
| `read:space:confluence` | `list_spaces` |
| `read:page:confluence` | `list_pages`, `get_page` |
| `write:page:confluence` | `create_page`, `update_page` |

Confluence answers HTTP 404 for a page that the account cannot view, and for a
page that does not exist. See
[Get page by id](https://developer.atlassian.com/cloud/confluence/rest/v2/api-group-page/#api-pages-id-get).

[Confluence client](/clients/confluence)
