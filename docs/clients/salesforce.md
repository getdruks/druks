---
title: "Salesforce client"
---

Pass the user’s [connected account](/build/python/oauth#read-a-connection) as `connection`.

```python
from druks.services.salesforce import Salesforce

client = await Salesforce.get_client(connection)
```

[API reference](https://developer.salesforce.com/docs/atlas.en-us.api_rest.meta/api_rest/intro_rest.htm)

- [`query(soql, *, max_records=2000)`](https://developer.salesforce.com/docs/atlas.en-us.api_rest.meta/api_rest/dome_query.htm)
- [`get_record(sobject, record_id, fields=None)`](https://developer.salesforce.com/docs/atlas.en-us.api_rest.meta/api_rest/resources_sobject_retrieve_get.htm)
- [`create_record(sobject, fields)`](https://developer.salesforce.com/docs/atlas.en-us.api_rest.meta/api_rest/dome_sobject_create.htm)
- [`update_record(sobject, record_id, fields)`](https://developer.salesforce.com/docs/atlas.en-us.api_rest.meta/api_rest/resources_sobject_retrieve_patch.htm)
- [`upsert_record(sobject, external_id_field, external_id, fields)`](https://developer.salesforce.com/docs/atlas.en-us.api_rest.meta/api_rest/dome_upsert.htm)

Use an external ID for an upsert. For a known record, pass its ID to `update_record`.

Errors include `SalesforceError`.

[Salesforce setup](/services/salesforce)
