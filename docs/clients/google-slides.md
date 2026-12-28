---
title: "Google Slides client"
---

Pass the user’s [connected account](/build/python/oauth#read-a-connection) as `connection`.

```python
from druks.services.google_slides import GoogleSlides

client = await GoogleSlides.get_client(connection)
```

[API reference](https://developers.google.com/workspace/slides/api/reference/rest)

- `get_presentation(presentation_id)`
- `create_presentation(title)`
- [`batch_update(presentation_id, body)`](https://developers.google.com/workspace/slides/api/reference/rest/v1/presentations/request)

Store the presentation ID and use object IDs in updates. Repeating an insert can duplicate content.

Errors include `GoogleError`.

[Google setup](/services/google)
