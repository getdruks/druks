---
title: "Hunter client"
---

```python
from druks.services.hunter import Hunter

client = await Hunter.get_client()
```

- [`search_domain(domain, params=None, *, max_results)`](https://hunter.io/api-documentation/v2#domain-search)
- [`find_email(domain, params)`](https://hunter.io/api-documentation/v2#email-finder)
- [`verify_email(email)`](https://hunter.io/api-documentation/v2#email-verifier)

Check the credit cost before you repeat a domain search, email lookup or verification.

Errors include `HunterError`.

[Hunter setup](/services/hunter)
