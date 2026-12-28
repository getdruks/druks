---
title: "DataForSEO client"
---

```python
from druks.services.dataforseo import Dataforseo

client = await Dataforseo.get_client()
```

- [`get_google_organic_serp(keyword, *, location_code, language_code, depth, **fields)`](https://docs.dataforseo.com/v3/serp/google/organic/live/advanced/)
- [`get_google_ads_search_volume(keywords, *, location_code, language_code, **fields)`](https://docs.dataforseo.com/v3/keywords_data/google_ads/search_volume/live/)

The client checks both request and task status. It returns the task. A repeat request can incur another charge.

Errors include `DataforseoError`.

[DataForSEO setup](/services/dataforseo)
