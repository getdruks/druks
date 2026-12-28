---
title: "Google Search Console client"
---

Pass the user’s [connected account](/build/python/oauth#read-a-connection) as `connection`.

```python
from druks.services.google_search_console import GoogleSearchConsole

client = await GoogleSearchConsole.get_client(connection)
```

[API reference](https://developers.google.com/webmaster-tools/v1/api_reference_index)

- `list_sites()`
- [`query_search_analytics(site_url, body)`](https://developers.google.com/webmaster-tools/v1/searchanalytics/query)

Use the exact property from `list_sites`, including the scheme or domain prefix.

Errors include `GoogleError`.

[Google setup](/services/google)
