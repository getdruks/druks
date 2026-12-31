---
title: "WooCommerce client"
---

```python
from druks.services.woocommerce import Woocommerce

client = await Woocommerce.get_client()
```

- [`list_orders(params=None)`](https://developer.woocommerce.com/docs/apis/rest-api/v3/orders/#list-all-orders)
- [`get_order(order_id)`](https://developer.woocommerce.com/docs/apis/rest-api/v3/orders/#retrieve-an-order)
- [`create_private_note(order_id, note)`](https://developer.woocommerce.com/docs/apis/rest-api/v3/order-notes/#create-an-order-note)
- [`list_products(params=None)`](https://developer.woocommerce.com/docs/apis/rest-api/v3/products/#list-all-products)
- [`get_product(product_id)`](https://developer.woocommerce.com/docs/apis/rest-api/v3/products/#retrieve-a-product)
- [`update_product(product_id, fields)`](https://developer.woocommerce.com/docs/apis/rest-api/v3/products/#update-a-product)
- [`list_variations(product_id, params=None)`](https://developer.woocommerce.com/docs/apis/rest-api/v3/product-variations/#list-all-product-variations)
- [`update_variation(product_id, variation_id, fields)`](https://developer.woocommerce.com/docs/apis/rest-api/v3/product-variations/#update-a-product-variation)

Check the order before adding a private note. A repeat request can add another note.

Errors include `WoocommerceError`.

[WooCommerce setup](/services/woocommerce)
