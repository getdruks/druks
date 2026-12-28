---
title: "Airtable client"
---

```python
from druks.services.airtable import Airtable

client = await Airtable.get_client()
```

[API reference](https://airtable.com/developers/web/api/introduction)

- [`list_bases()`](https://airtable.com/developers/web/api/list-bases)
- [`list_tables(base_id)`](https://airtable.com/developers/web/api/get-base-schema)
- [`list_records(base_id, table, body=None)`](https://airtable.com/developers/web/api/list-records)
- [`create_records(base_id, table, body)`](https://airtable.com/developers/web/api/create-records)
- [`update_records(base_id, table, body)`](https://airtable.com/developers/web/api/update-multiple-records)

Use IDs if people can rename fields. Send at most ten records per write. Use `performUpsert` with a unique field on `update_records` to avoid duplicate records.

Errors include `AirtableError`.

[Airtable setup](/services/airtable)
