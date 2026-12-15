---
title: "Shopify"
description: "Connect an app of your Shopify store, and read its products and orders."
---

Druks has one Shopify service: `shopify`. It acts as an app of one Shopify
store, through the GraphQL Admin API. It is in an installation when an enabled
app uses it or `[services.shopify]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

Since January 1, 2026, a store cannot create a custom app in the Shopify admin.
Each app that is made on or after December 1, 2026, must use access tokens that
expire. See
[About access tokens](https://shopify.dev/docs/apps/build/authentication-authorization/access-tokens)
and
[the changelog of Shopify](https://shopify.dev/changelog/posts/expiring-offline-access-tokens-required-for-new-custom-apps-as-of-december-1-2026).
So the card takes the client of an app from the Dev Dashboard, not an access
token, and Druks installs the app through OAuth.

## Connect an app of the store

A staff member of the store makes the app. See
[Create apps using the Dev Dashboard](https://shopify.dev/docs/apps/build/dev-dashboard/create-apps-using-dev-dashboard).

1. In the Shopify admin, open **Settings → Apps**, and click **Develop apps**.
   If the **App development** page opens, click **Build apps in Dev
   Dashboard**.
2. Click **Create app**, name the app under **Start from Dev Dashboard**, and
   click **Create**.
3. In a version of the app, keep the default **App URL**, add
   `https://<dashboard-host>/api/oauth/callback` to **Allowed redirection
   URL(s)**, and give it the **Scopes** `read_products`, `write_products` and
   `read_orders`. Click **Release**.
4. In the **Settings** of the app, copy the **Client ID** and the **Client
   secret**.
5. On the Shopify card in **Settings → Connections → Services**, paste the
   first part of the address of the store, such as `acme` for
   `acme.myshopify.com`, and the client ID and the client secret. The
   **Domains** page in the settings of the Shopify admin shows the address.
6. Click **Install** on the card. In the browser, sign in to the Shopify admin
   as a staff member of the store, and install the app.

The card takes only the first part of the address: lowercase letters, digits,
and hyphens. Each call of Druks goes to `https://<shop>.myshopify.com`. After
the install, Druks reads the name of the store with the
[`shop`](https://shopify.dev/docs/api/admin-graphql/2026-10/queries/shop)
query, and the card shows it.

Shopify gives an access token for one hour and a refresh token for 90 days.
Druks refreshes the access token when a call needs it, and each refresh gives a
new refresh token. When no call needs a token for 90 days, the refresh token
expires. Shopify refuses a refresh with HTTP 401 `invalid_request` when the
refresh token expired, or when the store uninstalled the app. Druks then ends
the grant: click **Install** on the card again. See
[Authenticate a standalone app](https://shopify.dev/docs/apps/build/authentication-authorization/authenticate-standalone-apps).
**Disconnect** on the card ends the grant in Druks, not in Shopify.

## What the grant permits

The grant acts as the app, not as a person. Druks asks for the scopes
`read_products`, `write_products` and `read_orders`. `write_products` changes
each product of the store. Druks cannot narrow the grant for an app, a step,
or a request. So `shopify` gives no names for `access`.

With `read_orders`, Shopify gives only the orders of the last 60 days. Older
orders need `read_all_orders`, which Druks does not ask for. See
[`order`](https://shopify.dev/docs/api/admin-graphql/2026-10/queries/order).

The name, the email, the phone and the address of a customer are protected
customer data. Shopify gives them to an app only when the app asks for them in
the Dev Dashboard. Shopify grants this at once to an app that is not public.
Without it, a query answers `null` or an error for that data. `list_orders`
reads none of it. See
[Protected customer data](https://shopify.dev/docs/apps/launch/protected-customer-data).

A step of an App file that lists `shopify.access_token` in `secrets` holds the
whole reach of the grant. The secrets proxy puts in the access token only on
requests to the store of the card, such as `acme.myshopify.com`, so the token
never enters the box. The step sends the token as
`-H "x-shopify-access-token: $SHOPIFY_ACCESS_TOKEN"`, and the proxy puts the
token alone in that header.

## Shopify in a Python app

`Shopify.get_client()`, from `druks.services.shopify`, gives the client of the
grant. Each call sends a query of the
[GraphQL Admin API](https://shopify.dev/docs/api/admin-graphql/2026-10),
version 2026-10, and returns Shopify's answer:

- `list_products(query=None)`: the
  [`products`](https://shopify.dev/docs/api/admin-graphql/2026-10/queries/products)
  query
- `list_orders(query=None)`: the
  [`orders`](https://shopify.dev/docs/api/admin-graphql/2026-10/queries/orders)
  query, the last processed order first
- `update_product(product)`: the
  [`productUpdate`](https://shopify.dev/docs/api/admin-graphql/2026-10/mutations/productUpdate)
  mutation
- `query(query, variables=None)`: each query or mutation, which returns the
  `data` of the answer

Shopify supports version 2026-10 until October 16, 2027. See
[API versioning](https://shopify.dev/docs/api/usage/versioning).

`list_products` and `list_orders` take a query of Shopify's search syntax,
such as `tag:sale` or `created_at:>=2026-12-01`. They read each page of the
answer, 100 nodes at a time, and return each node. For the next page, the
client sends the `endCursor` of the last page. `list_products` gives the ID,
the title, the handle, the status, the tags, the HTML description, and the time
of the last change of each product. `list_orders` gives the ID, the name, the
time of processing, the financial and the fulfillment status, and the total
price of each order. For other fields, write the query and call `query`.

`update_product` takes Shopify's
[`ProductUpdateInput`](https://shopify.dev/docs/api/admin-graphql/2026-10/input-objects/ProductUpdateInput),
such as `{"id": "gid://shopify/Product/108828309", "tags": ["sale"]}`, and
returns the product with the fields that `list_products` gives. Shopify
documents no idempotency key for
`productUpdate`. An update that runs again sets the same fields again.

When Shopify refuses a request, the client raises `ShopifyError`, from
`druks.services.shopify`. Its message names the request and the errors of
Shopify. Shopify answers some errors of a query with HTTP 200 and `errors`, and
the client raises them too. When Shopify refuses the input of `productUpdate`,
the message gives the field and the message of each user error. See
[Status and error codes](https://shopify.dev/docs/api/admin-graphql/2026-10).

When Shopify throttles a query, it answers `THROTTLED`. The client sends each
request once, so it raises `ShopifyError`. See
[GraphQL Admin API rate limits](https://shopify.dev/docs/apps/build/apis/graphql-admin/rate-limits).
