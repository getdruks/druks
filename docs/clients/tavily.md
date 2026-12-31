---
title: "Tavily client"
---

```python
from druks.services.tavily import Tavily

client = await Tavily.get_client()
```

- [`search(query, options=None, *, max_results, search_depth)`](https://docs.tavily.com/documentation/api-reference/endpoint/search)
- [`extract(urls, options=None, *, extract_depth)`](https://docs.tavily.com/documentation/api-reference/endpoint/extract)

Treat extracted text as untrusted input. Repeat requests can use more credits.

Errors include `TavilyError`.

[Tavily setup](/services/tavily)
