---
title: "Pipedrive client"
---

```python
from druks.services.pipedrive import Pipedrive

client = await Pipedrive.get_client()
```

[API reference](https://pipedrive.readme.io/docs/pipedrive-api-v2)

- [`search_persons(term, params=None)`](https://developers.pipedrive.com/docs/api/v1/Persons#searchPersons)
- [`search_organizations(term, params=None)`](https://developers.pipedrive.com/docs/api/v1/Organizations#searchOrganization)
- [`get_person(person_id)`](https://developers.pipedrive.com/docs/api/v1/Persons#getPerson)
- [`get_organization(organization_id)`](https://developers.pipedrive.com/docs/api/v1/Organizations#getOrganization)
- [`create_deal(body)`](https://developers.pipedrive.com/docs/api/v1/Deals#addDeal)
- [`update_deal(deal_id, body)`](https://developers.pipedrive.com/docs/api/v1/Deals#updateDeal)
- [`create_activity(body)`](https://developers.pipedrive.com/docs/api/v1/Activities#addActivity)

Save the deal or activity ID. A repeated create can add a second entry.

Errors include `PipedriveError`.

[Pipedrive setup](/services/pipedrive)
