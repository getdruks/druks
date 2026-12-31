---
title: "Webflow client"
---

```python
from druks.services.webflow import Webflow

client = await Webflow.get_client()
```

[API reference](https://developers.webflow.com/data/reference/rest-introduction)

- [`list_sites()`](https://developers.webflow.com/data/reference/sites/list)
- [`get_site(site_id)`](https://developers.webflow.com/data/reference/sites/get)
- [`list_collections(site_id)`](https://developers.webflow.com/data/reference/cms/collections/list)
- [`get_collection(collection_id)`](https://developers.webflow.com/data/reference/cms/collections/get)
- [`list_items(collection_id, params=None)`](https://developers.webflow.com/data/reference/cms/collection-items/staged-items/list-items)
- [`get_item(collection_id, item_id, params=None)`](https://developers.webflow.com/data/reference/cms/collection-items/staged-items/get-item)
- [`create_items(collection_id, body)`](https://developers.webflow.com/data/reference/cms/collection-items/staged-items/create-items)
- [`update_items(collection_id, body)`](https://developers.webflow.com/data/reference/cms/collection-items/staged-items/update-items)
- [`publish_items(collection_id, body)`](https://developers.webflow.com/data/reference/cms/collection-items/staged-items/publish-item)

Updating an item and publishing it are separate operations. Check the item IDs before publishing.

Errors include `WebflowError`.

[Webflow setup](/services/webflow)
