---
title: "WooCommerce"
description: "Connect a WooCommerce REST API key, and see what it permits."
---

Druks has one WooCommerce service: `woocommerce`. It acts with one REST API key
of a WooCommerce store. It is in an installation when an enabled app uses it or
`[services.woocommerce]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect a REST API key

1. In the WordPress admin of the store, open **WooCommerce → Settings →
   Advanced → REST API**, and add a key. See
   [Generating API keys](https://developer.woocommerce.com/docs/apis/rest-api/authentication/#generating-api-keys-in-the-wordpress-admin-interface).
2. Select the WordPress user that your apps act as. Give the key **Read/Write**
   access, or **Read** access when your apps only read. See
   [What the key permits](#what-the-key-permits).
3. Generate the key, and copy the consumer key and the consumer secret.
   WooCommerce hides the consumer secret after you leave the page.
4. On the WooCommerce card in **Settings → Connections → Services**, enter the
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

## What the key permits

A key acts with its Read, Write, or Read/Write access, and with the roles and
capabilities of its WordPress user. See
[REST API keys](https://developer.woocommerce.com/docs/apis/rest-api/authentication/#rest-api-keys).
The check reads orders, so the key needs Read or Read/Write access, and its
user must be able to read orders. The calls that change the store need
Read/Write access. Druks cannot narrow the key for an app, a step, or a request,
so `woocommerce` gives no names for `access`.

A step of an App file that lists `woocommerce.api_key` in `secrets` holds the
whole reach of the key. The secrets proxy puts in the consumer secret only on
requests to the store domain of the card, so the secret never enters the box.
The box also holds the store domain in `WOOCOMMERCE_STORE_DOMAIN` and the
consumer key in `WOOCOMMERCE_CONSUMER_KEY`. The step sends the consumer secret
as the Basic password, as `-u "$WOOCOMMERCE_CONSUMER_KEY:$WOOCOMMERCE_API_KEY"`,
and the proxy sends WooCommerce `Basic` of the consumer key of the card and the
real consumer secret.

## WooCommerce in a Python app

`Woocommerce.get_client()`, from `druks.services.woocommerce`, gives the client
of the key, in the store of the card. Its calls return WooCommerce's JSON as it
is. Each path is under `/wp-json/wc/v3`:

- `list_orders(params=None)`:
  [`GET /orders`](https://developer.woocommerce.com/docs/apis/rest-api/v3/orders/#list-all-orders)
- `get_order(order_id)`:
  [`GET /orders/<id>`](https://developer.woocommerce.com/docs/apis/rest-api/v3/orders/#retrieve-an-order)
- `create_private_note(order_id, note)`:
  [`POST /orders/<id>/notes`](https://developer.woocommerce.com/docs/apis/rest-api/v3/order-notes/#create-an-order-note),
  with `customer_note` false, so WooCommerce does not show the note to the
  customer or notify them
- `list_products(params=None)`:
  [`GET /products`](https://developer.woocommerce.com/docs/apis/rest-api/v3/products/#list-all-products)
- `get_product(product_id)`:
  [`GET /products/<id>`](https://developer.woocommerce.com/docs/apis/rest-api/v3/products/#retrieve-a-product)
- `update_product(product_id, fields)`:
  [`PUT /products/<id>`](https://developer.woocommerce.com/docs/apis/rest-api/v3/products/#update-a-product)
- `list_variations(product_id, params=None)`:
  [`GET /products/<product_id>/variations`](https://developer.woocommerce.com/docs/apis/rest-api/v3/product-variations/#list-all-product-variations)
- `update_variation(product_id, variation_id, fields)`:
  [`PUT /products/<product_id>/variations/<id>`](https://developer.woocommerce.com/docs/apis/rest-api/v3/product-variations/#update-a-product-variation)

`params` holds WooCommerce's query parameters, such as `status` for orders.
`fields` holds the properties of the product or the variation that change, such
as `description` and `stock_quantity`. A list call asks for each page in turn,
up to the number of pages in the `X-WP-TotalPages` header. See
[Pagination](https://developer.woocommerce.com/docs/apis/rest-api/#pagination).

Each call goes to the store domain of the card. The client follows no redirect,
and no address in an answer, such as the `Link` header of a list, so it sends
the key only to the store. A redirect raises `WoocommerceError`.

Make each change in a step. When the run resumes, Druks reads the answer from
the checkpoint of the step. WooCommerce takes no idempotency key. A step that
runs again after an interruption adds its note again, and an update sets the
same values again.

When WooCommerce refuses a request, the client raises `WoocommerceError`, from
`druks.services.woocommerce`. Its message names the request, and WooCommerce's
status, error code, and message. WooCommerce answers HTTP 401 for an
authentication or permission error, such as an incorrect key. See
[Errors](https://developer.woocommerce.com/docs/apis/rest-api/#errors).
