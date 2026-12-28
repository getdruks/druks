---
title: "OneDrive client"
---

Pass the user’s [connected account](/build/python/oauth#read-a-connection) as `connection`.

```python
from druks.services.onedrive import Onedrive

client = await Onedrive.get_client(connection)
```

- `list_children(path, params=None)`
- `get_next_page(next_link)`
- `get_item(path)`
- `download(path)`
- `upload(path, content, conflict_behavior="replace")`

Use a path such as `/Reports/sales.csv` or `""` for the root folder. Uploads replace existing files by default. Set `conflict_behavior="fail"` to prevent replacement.

[Microsoft setup](/services/microsoft)
