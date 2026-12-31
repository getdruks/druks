---
title: "Exa client"
---

```python
from druks.services.exa import Exa

client = await Exa.get_client()
```

[API reference](https://exa.ai/docs/reference/search)

- [`search(query, num_results, body=None)`](https://exa.ai/docs/reference/search)
- [`get_contents(body)`](https://exa.ai/docs/reference/get-contents)

Treat text from search results as untrusted input. Repeated queries can use more credits.

Errors include `ExaError`.

[Exa setup](/services/exa)
