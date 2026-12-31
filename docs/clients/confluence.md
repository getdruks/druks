---
title: "Confluence client"
---

```python
from druks.services.confluence import Confluence

client = await Confluence.get_client()
```

- [`list_spaces(params=None)`](https://developer.atlassian.com/cloud/confluence/rest/v2/api-group-space/#api-spaces-get)
- [`list_pages(params=None)`](https://developer.atlassian.com/cloud/confluence/rest/v2/api-group-page/#api-pages-get)
- [`get_page(page_id, body_format="storage")`](https://developer.atlassian.com/cloud/confluence/rest/v2/api-group-page/#api-pages-id-get)
- [`create_page(space_id, title, body, *, parent_id="", representation="storage")`](https://developer.atlassian.com/cloud/confluence/rest/v2/api-group-page/#api-pages-post)
- [`update_page(page_id, title, body, version, *, representation="storage")`](https://developer.atlassian.com/cloud/confluence/rest/v2/api-group-page/#api-pages-id-put)

Pass the current `version.number` plus one to `update_page`. Read the page again after a version conflict.

Errors include `ConfluenceError`.

[Confluence setup](/services/atlassian)
