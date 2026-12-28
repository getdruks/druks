---
title: "Shopify"
---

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
5. On the Shopify card in **Settings → Connections**, paste the
   first part of the address of the store, such as `acme` for
   `acme.myshopify.com`, and the client ID and the client secret. The
   **Domains** page in the settings of the Shopify admin shows the address.
6. Select **Continue to Shopify**. In the browser, sign in to the Shopify admin
   as a staff member of the store, and install the app.

Use lowercase letters, digits and hyphens for the shop name. Druks calls `https://<shop>.myshopify.com`.
Confirm the [store name](https://shopify.dev/docs/api/admin-graphql/2026-10/queries/shop) on the Shopify page.

If a refresh fails with HTTP 401 `invalid_request`, check whether the store uninstalled the app or the [refresh token expired](https://shopify.dev/docs/apps/build/authentication-authorization/authenticate-standalone-apps). Select **Reconnect**.
**Disconnect** removes access in Druks. Uninstall the app in Shopify separately.

## Access

All runs act as the store app. `write_products` permits edits to every product.

With `read_orders`, Shopify gives only the orders of the last 60 days. Older
orders need `read_all_orders`, which Druks does not ask for. See
[`order`](https://shopify.dev/docs/api/admin-graphql/2026-10/queries/order).

Shopify restricts [protected customer data](https://shopify.dev/docs/apps/launch/protected-customer-data), including names, addresses, email and phone numbers. `list_orders` requests none of these fields.

[Shopify client](/clients/shopify)
