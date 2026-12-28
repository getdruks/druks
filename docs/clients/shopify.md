---
title: "Shopify client"
---

```python
from druks.services.shopify import Shopify

client = await Shopify.get_client()
```

[API reference](https://shopify.dev/docs/api/admin-graphql/2026-10)

- [`list_products(query=None)`](https://shopify.dev/docs/api/admin-graphql/2026-10/queries/products)
- [`list_orders(query=None)`](https://shopify.dev/docs/api/admin-graphql/2026-10/queries/orders)
- [`update_product(product)`](https://shopify.dev/docs/api/admin-graphql/2026-10/mutations/productUpdate)
- `query(query, variables=None)`

Check the store and product ID before an update. The client raises `ShopifyError` for GraphQL errors even when HTTP returns 200.

[Shopify setup](/services/shopify)
