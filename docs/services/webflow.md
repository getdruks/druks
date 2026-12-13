---
title: "Webflow"
description: "Connect a site token of Webflow to stage and publish CMS items, and see what it reaches."
---

Druks has one Webflow service: `webflow`. It acts with one site token of one
Webflow site, on version 2 of Webflow's Data API. It is in an installation
when an enabled app uses it or `[services.webflow]` in `druks.toml` turns it
on. See [Services of Druks](/configuration#services-of-druks).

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
   the Webflow card in **Settings → Connections → Services**.

Druks checks the token with
[`GET /v2/sites`](https://developers.webflow.com/data/reference/sites/list),
and the card shows the name of the site.

To add a scope, generate a new token with it, paste the new token on the card,
and revoke the old token in **API access**. A token expires after 365 days in
which nothing calls Webflow with it. See
[Site token](https://developers.webflow.com/data/reference/authentication/site-token).

## What the site token permits

A site token reaches the one site that it was made for, with each of its
scopes. `cms:read` and `cms:write` reach each collection and each item of the
site. Druks cannot narrow the token to a collection, or for an app, a step, or
a request, because Webflow gives no token with less. So `webflow` gives no
names for `access`. Give the token only the scopes that your apps need.

`cms:write` both changes items and publishes them. Webflow has no scope that
stages items but does not publish them.

A step of an App file that lists `webflow.api_key` in `secrets` holds the
whole reach of the token. The secrets proxy puts in the token only on requests
to `api.webflow.com`, so the token never enters the box.

## Webflow in a Python app

`Webflow.get_client()`, from `druks.services.webflow`, gives the client of the
token. It makes these calls of the
[Webflow Data API](https://developers.webflow.com/data/reference/rest-introduction).
Each call sends Webflow's JSON as it is, and returns Webflow's answer:

- `list_sites()`:
  [List Sites](https://developers.webflow.com/data/reference/sites/list)
- `get_site(site_id)`:
  [Get Site](https://developers.webflow.com/data/reference/sites/get)
- `list_collections(site_id)`:
  [List Collections](https://developers.webflow.com/data/reference/cms/collections/list)
- `get_collection(collection_id)`:
  [Get Collection Details](https://developers.webflow.com/data/reference/cms/collections/get)
- `list_items(collection_id, params=None)`:
  [List Items](https://developers.webflow.com/data/reference/cms/collection-items/staged-items/list-items)
- `get_item(collection_id, item_id, params=None)`:
  [Get Item](https://developers.webflow.com/data/reference/cms/collection-items/staged-items/get-item)
- `create_items(collection_id, body)`:
  [Create Items](https://developers.webflow.com/data/reference/cms/collection-items/staged-items/create-items)
- `update_items(collection_id, body)`:
  [Update Items](https://developers.webflow.com/data/reference/cms/collection-items/staged-items/update-items)
- `publish_items(collection_id, body)`:
  [Publish Items](https://developers.webflow.com/data/reference/cms/collection-items/staged-items/publish-item)

A call names a site, a collection, an item, and a locale by its id.
`get_site` gives the `cmsLocaleId` of each locale of the site. See
[Localization with the CMS API](https://developers.webflow.com/data/docs/working-with-localization/localize-cms-content).
`get_collection` gives the schema of the collection: the `slug`, the `type`,
and the validations of each field. An item holds its values in `fieldData`, by
field slug. A Reference field takes the id of an item, and a MultiReference
field takes a list of ids. See
[Field types & item values](https://developers.webflow.com/data/reference/field-types-item-values).

`params` are Webflow's query parameters, such as
`{"cmsLocaleId": cms_locale_id}` for one locale, or
`{"slug": "mostly-harmless"}` for the item with that slug. `list_items` reads
each page of the list, 100 items at a time, and returns the items in order.

`create_items` and `update_items` change staged items, and publish nothing.
Each entry of `items` in `body` holds the `fieldData` of one item, and can hold
its `isDraft` and `isArchived` flags. `create_items` makes an item a draft
unless its entry sets `"isDraft": False`, and makes it in the primary locale
unless the entry names `cmsLocaleIds`. `update_items` names each item by its
`id`, and changes the item in the primary locale unless the entry names its
`cmsLocaleId`. A live item keeps its live content until it is published again.
One call takes at most 100 items, and `create_items` counts each locale of an
item as one item.

An item with `"isDraft": False` goes live at the next publish of the whole
site, and a person can start that publish in Webflow. Keep `isDraft` true on
an item that only `publish_items` may publish.

`publish_items` publishes only the items that `body` names: their ids in
`itemIds`, or each id with its `cmsLocaleIds` in `items`. It publishes no other
content of the site. See
[Publishing with the CMS API](https://developers.webflow.com/data/docs/working-with-the-cms/publishing).
Webflow answers with `publishedItemIds`, and with `errors` for each item that
it did not publish, such as an id that it does not know. The call raises no
error for them, so read `errors`. The client has no call that publishes the
whole site.

Webflow takes no idempotency key. A create that runs again sends the items
again. A step that stops after Webflow made the items runs again. So look for
the slug with `list_items(collection_id, {"slug": slug})` before you create an
item, or create it in a step of its own with no `retries`. Keep the id of the
item for the steps that follow.

When Webflow refuses a request, the client raises `WebflowError`, from
`druks.services.webflow`. Its message names the request, Webflow's status,
error code, and message, and the `details` that name each value that Webflow
refused. Webflow refuses a token that it does not know with HTTP 401, and an
action that the token has no permission for with HTTP 403. See
[Error handling](https://developers.webflow.com/data/reference/error-handling).
The client sends each request once, so a 429 of the
[rate limits](https://developers.webflow.com/data/reference/rate-limits)
raises `WebflowError` too. Webflow allows each token 60 requests a minute on a
Starter or a Basic site plan, and 120 on a CMS, an eCommerce, or a Business
site plan.
