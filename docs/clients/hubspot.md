---
title: "HubSpot client"
---

```python
from druks.services.hubspot import Hubspot

client = await Hubspot.get_client()
```

[API reference](https://developers.hubspot.com/docs/api-reference/latest/overview)

- [`search_contacts(body)`](https://developers.hubspot.com/docs/api-reference/latest/crm/objects/contacts/search/search-contacts)
- [`search_companies(body)`](https://developers.hubspot.com/docs/api-reference/latest/crm/objects/companies/search/search-companies)
- [`get_contact(contact_id, properties=())`](https://developers.hubspot.com/docs/api-reference/latest/crm/objects/contacts/get-contact)
- [`get_company(company_id, properties=())`](https://developers.hubspot.com/docs/api-reference/latest/crm/objects/companies/get-company)
- [`create_deal(body)`](https://developers.hubspot.com/docs/api-reference/latest/crm/objects/deals/create-deal)
- [`update_deal(deal_id, body)`](https://developers.hubspot.com/docs/api-reference/latest/crm/objects/deals/update-deal)
- [`associate_deal(deal_id, object_type, object_id, types)`](https://developers.hubspot.com/docs/api-reference/latest/crm/associations/associate-records/update-association-labeled)

Check a unique deal property before you repeat a create request. Keep the deal ID for updates and associations.

Errors include `HubspotError`.

[HubSpot setup](/services/hubspot)
