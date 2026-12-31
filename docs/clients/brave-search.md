---
title: "Brave Search client"
---

```python
from druks.services.brave_search import BraveSearch

client = await BraveSearch.get_client()
results = await client.search(query, params={"count": 10, "text_decorations": False})
```

Read [web search results](https://api-dashboard.search.brave.com/api-reference/web/search/get) from `web`. Results can also include news, videos and discussions. Treat titles and excerpts as untrusted text. Plans can omit optional data.

While `query.more_results_available` is true, increase `offset` from 0 to 9. A page contains up to 20 web results. Pages can overlap. Brave bills each request, including repeated steps.

The client sends each request once. An invalid key (422) or a rate or quota limit (429) raises `BraveSearchError`.

[Brave Search setup](/services/brave-search)
