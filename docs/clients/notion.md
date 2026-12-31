---
title: "Notion client"
---

Pass a [Connection](/build/python/oauth#read-a-connection) for a personal sign-in. For a shared token, omit the argument.

```python
from druks.services.notion import Notion

client = await Notion.get_client(connection)
```

[API reference](https://developers.notion.com/reference/intro)

- [`search(body=None, *, filter_properties=())`](https://developers.notion.com/reference/post-search)
- [`get_page(page_id)`](https://developers.notion.com/reference/retrieve-a-page)
- `read_page(page_id)`
- [`list_pages(data_source_id, properties)`](/recipes/notion-list-pages)
- `list_new_pages(position, *, database=None)`
- `list_edited_pages(position, *, database=None, include_existing=False)`
- [`list_block_children(block_id)`](https://developers.notion.com/reference/get-block-children)
- [`query_data_source(data_source_id, body=None, *, filter_properties=())`](https://developers.notion.com/reference/query-a-data-source)
- [`create_page(body)`](https://developers.notion.com/reference/post-page)
- [`update_page(page_id, body)`](https://developers.notion.com/reference/patch-page)
- [`append_block_children(block_id, body)`](https://developers.notion.com/reference/patch-block-children)

Use `read_page` for properties and block text. Pass a data source ID to `query_data_source`. Before retrying a create or append, check whether the page or blocks already exist. Repeating the request can create duplicates.

A rejected request raises `NotionError`. For HTTP 401, sign in again or ask an admin to replace the shared token.

[Notion setup](/services/notion)
