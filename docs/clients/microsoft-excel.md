---
title: "Microsoft Excel client"
---

Pass the user’s [connected account](/build/python/oauth#read-a-connection) as `connection`.

```python
from druks.services.microsoft_excel import MicrosoftExcel

client = await MicrosoftExcel.get_client(connection)
```

- `list_worksheets(drive_id, item_id)`
- `list_tables(drive_id, item_id)`
- `get_range(drive_id, item_id, worksheet, address)`
- `update_range(drive_id, item_id, worksheet, address, body)`
- `add_table_rows(drive_id, item_id, table, body)`

Excel requires write access even for reads. Check the workbook and range before a write. Repeating an append can create duplicate rows.

[Microsoft setup](/services/microsoft)
