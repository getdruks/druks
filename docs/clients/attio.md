---
title: "Attio client"
---

```python
from druks.services.attio import Attio

client = await Attio.get_client()
```

[API reference](https://docs.attio.com/rest-api/overview)

- [`query_records(object_id, body=None)`](https://docs.attio.com/rest-api/endpoint-reference/records/list-records)
- [`assert_record(object_id, matching_attribute, body, *, multiselect_values="replace")`](https://docs.attio.com/rest-api/endpoint-reference/records/upsert-a-record)
- [`assert_entry(list_id, body, *, multiselect_values="replace")`](https://docs.attio.com/rest-api/endpoint-reference/entries/upsert-a-list-entry-by-parent)
- [`create_note(body)`](https://docs.attio.com/rest-api/endpoint-reference/notes/create-a-note)

Set `matching_attribute` to a unique field for `assert_record`. Repeating a note creation can add a second note.

Errors include `AttioError`.

[Attio setup](/services/attio)
