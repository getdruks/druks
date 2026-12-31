---
title: "Xero client"
---

Pass the user’s [connected account](/build/python/oauth#read-a-connection) as `connection`.

```python
from druks.services.xero import Xero

client = await Xero.get_client(connection)
```

[API reference](https://developer.xero.com/documentation/api/accounting/overview)

- [`list_tenants()`](https://developer.xero.com/documentation/guides/oauth2/tenants)
- [`list_contacts(**params)`](https://developer.xero.com/documentation/api/accounting/contacts)
- [`list_invoices(**params)`](https://developer.xero.com/documentation/api/accounting/invoices)
- [`create_contact(contact, *, idempotency_key)`](https://developer.xero.com/documentation/api/accounting/contacts)
- [`update_contact(contact_id, contact, *, idempotency_key)`](https://developer.xero.com/documentation/api/accounting/contacts)
- [`create_draft_invoice(invoice, *, idempotency_key)`](https://developer.xero.com/documentation/api/accounting/invoices)

The client uses the organization configured on the card. Verify the invoice currency. Reuse `idempotency_key` when retrying the same write.

Errors include `ValueError`, `XeroError`.

[Xero setup](/services/xero)
