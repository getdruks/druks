---
title: "Google Docs client"
---

Pass the user’s [connected account](/build/python/oauth#read-a-connection) as `connection`.

```python
from druks.services.google_docs import GoogleDocs

client = await GoogleDocs.get_client(connection)
```

[API reference](https://developers.google.com/docs/api/reference/rest)

- `get_document(document_id)`
- `create_document(title)`
- `batch_update(document_id, body)`

Keep the document ID. Check the document after an interrupted batch update before inserting the same content again.

[Google setup](/services/google)
