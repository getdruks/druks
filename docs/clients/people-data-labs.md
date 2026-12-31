---
title: "People Data Labs client"
---

```python
from druks.services.people_data_labs import PeopleDataLabs

client = await PeopleDataLabs.get_client()
```

[API reference](https://docs.peopledatalabs.com/docs/introduction)

- [`enrich_person(params, *, min_likelihood)`](https://docs.peopledatalabs.com/docs/reference-person-enrichment-api)
- [`enrich_company(params, *, min_likelihood)`](https://docs.peopledatalabs.com/docs/reference-company-enrichment-api)

If no record meets `min_likelihood`, the client raises `PeopleDataLabsError` with HTTP 404. Check the input and credit cost before repeating an enrichment.

[People Data Labs setup](/services/people-data-labs)
