---
title: "Apollo client"
---

```python
from druks.services.apollo import Apollo

client = await Apollo.get_client()
```

[API reference](https://docs.apollo.io/reference/apollo-api)

- [`search_people(filters, *, per_page, page=1)`](https://docs.apollo.io/reference/people-api-search)
- [`search_organizations(filters, *, per_page, page=1)`](https://docs.apollo.io/reference/organization-search)
- [`enrich_person(identifiers, *, reveal_personal_emails)`](https://docs.apollo.io/reference/people-enrichment)
- [`enrich_organization(identifiers)`](https://docs.apollo.io/reference/organization-enrichment)

Search before enrichment. Repeating enrichment can consume credits again.

Errors include `ApolloError`.

[Apollo setup](/services/apollo)
