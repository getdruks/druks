---
title: "QuickBooks Online client"
---

Pass the user’s [connected account](/build/python/oauth#read-a-connection) as `connection`.

```python
from druks.services.quickbooks import Quickbooks

client = await Quickbooks.get_client(connection)
```

[API reference](https://developer.intuit.com/app/developer/qbo/docs/learn/explore-the-quickbooks-online-api)

- [`list_entities(entity, where="")`](https://developer.intuit.com/app/developer/qbo/docs/learn/explore-the-quickbooks-online-api/data-queries)
- [`list_customers(where="")`](https://developer.intuit.com/app/developer/qbo/docs/api/accounting/all-entities/customer)
- [`list_invoices(where="")`](https://developer.intuit.com/app/developer/qbo/docs/api/accounting/all-entities/invoice)
- [`get_item(item_id)`](https://developer.intuit.com/app/developer/qbo/docs/api/accounting/all-entities/item)
- [`create_estimate(estimate, *, request_id)`](https://developer.intuit.com/app/developer/qbo/docs/api/accounting/all-entities/estimate)
- [`update_estimate(estimate_id, changes, *, sync_token, request_id)`](https://developer.intuit.com/app/developer/qbo/docs/learn/explore-the-quickbooks-online-api)

Check the company and environment before a write. Reuse `request_id` when retrying the same write. For an update, pass the current estimate’s `SyncToken` as `sync_token`.

Errors include `QuickbooksError`.

[QuickBooks Online setup](/services/quickbooks)
