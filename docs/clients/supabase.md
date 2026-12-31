---
title: "Supabase client"
---

```python
from druks.services.supabase import Supabase

client = await Supabase.get_client()
```

[API reference](https://docs.postgrest.org/en/stable/references/api/tables_views.html)

- `select(table, params=None)`
- `insert(table, rows, *, on_conflict="")`
- `update(table, params, values)`
- `upload(bucket, path, content, content_type, *, upsert=True)`
- `download(bucket, path)`

Filter the query to the intended rows. This key bypasses row policies. Uploads overwrite existing objects unless you set `upsert=False`.

Errors include `SupabaseError`.

[Supabase setup](/services/supabase)
