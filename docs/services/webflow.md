---
title: "Webflow"
---

## Connect a site token

Only a site administrator can make a site token, and a site can have at most
five tokens.

1. In your Webflow workspace, click the gear icon of the site to open its
   settings.
2. Select **Apps & integrations**, and scroll to **API access**.
3. Click **Generate API token**, and give the token a name, such as `Druks`.
4. Choose the [scopes](https://developers.webflow.com/data/reference/scopes)
   that your apps need:
   - `sites:read`. Druks checks the token with it, so each token needs it.
     `list_sites` and `get_site` use it too.
   - `cms:read` for `list_collections`, `get_collection`, `list_items`, and
     `get_item`
   - `cms:write` for `create_items`, `update_items`, and `publish_items`
5. Click **Generate token**, and copy the token. Paste it as the API key on
   the Webflow card in **Settings → Connections**.

Druks checks the token with
[`GET /v2/sites`](https://developers.webflow.com/data/reference/sites/list),
and the card shows the name of the site.

To add a scope, generate a new token with it, paste the new token on the card,
and revoke the old token in **API access**. A token expires after 365 days in
which nothing calls Webflow with it. See
[Site token](https://developers.webflow.com/data/reference/authentication/site-token).

## Access

Each scope applies to the whole site, including every collection and item.
**`cms:write` also permits publishing.** Webflow has no separate scope for staging edits.

[Webflow client](/clients/webflow)
