---
title: "SharePoint client"
---

Pass the user’s [connected account](/build/python/oauth#read-a-connection) as `connection`.

```python
from druks.services.sharepoint import Sharepoint

client = await Sharepoint.get_client(connection)
```

[API reference](https://learn.microsoft.com/en-us/graph/api/resources/sharepoint)

- `get_site(hostname, path)`
- `list_lists(site_id)`
- `list_items(site_id, list_id, params=None)`
- `get_next_page(next_link)`
- `get_item(site_id, list_id, item_id)`
- `create_item(site_id, list_id, body)`
- `update_item(site_id, list_id, item_id, body, etag)`

Pass the current item’s `eTag` as `etag` to `update_item`. If Graph returns HTTP 412, read the item again.

Errors include `MicrosoftError`.

[Microsoft setup](/services/microsoft)
