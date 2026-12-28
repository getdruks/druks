---
title: "WooCommerce"
---

## Connect a REST API key

1. In the WordPress admin of the store, open **WooCommerce → Settings →
   Advanced → REST API**, and add a key. See
   [Generating API keys](https://developer.woocommerce.com/docs/apis/rest-api/authentication/#generating-api-keys-in-the-wordpress-admin-interface).
2. Select a WordPress user who can read orders. Give the key **Read** access. Choose **Read/Write** if your apps change the store.
3. Generate the key, and copy the consumer key and the consumer secret.
   WooCommerce hides the consumer secret after you leave the page.
4. On the WooCommerce card in **Settings → Connections**, enter the
   domain of the store, such as `shop.example.com`, with no `https://`, path,
   or port. Paste the consumer key, and paste the consumer secret as the API
   key.

Druks calls the store at `https://<store domain>/wp-json/wc/v3`, so the site
needs pretty permalinks. See
[Requirements](https://developer.woocommerce.com/docs/apis/rest-api/#requirements).
Druks sends the consumer key and the consumer secret with Basic auth over
HTTPS. See
[Authentication over HTTPS](https://developer.woocommerce.com/docs/apis/rest-api/authentication/#authentication-over-https).
Druks checks the key with
[`GET /wp-json/wc/v3/orders`](https://developer.woocommerce.com/docs/apis/rest-api/v3/orders/#list-all-orders).

## Access

Both the [key](https://developer.woocommerce.com/docs/apis/rest-api/authentication/#rest-api-keys) and the WordPress user must allow each operation.
A write-only key fails the connection check because it cannot read orders.

[WooCommerce client](/clients/woocommerce)
