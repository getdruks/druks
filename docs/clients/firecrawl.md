---
title: "Firecrawl client"
---

```python
from druks.services.firecrawl import Firecrawl

client = await Firecrawl.get_client()
```

[API reference](https://docs.firecrawl.dev/api-reference/v2-introduction)

- [`scrape(url, options=None)`](https://docs.firecrawl.dev/api-reference/endpoint/scrape)
- [`map_site(url, options=None)`](https://docs.firecrawl.dev/api-reference/endpoint/map)
- [`start_crawl(url, options=None, *, limit)`](https://docs.firecrawl.dev/api-reference/endpoint/crawl-post)
- [`get_crawl(crawl_id)`](https://docs.firecrawl.dev/api-reference/endpoint/crawl-get)
- `list_crawl_pages(crawl_id)`
- [`get_crawl_errors(crawl_id)`](https://docs.firecrawl.dev/api-reference/endpoint/crawl-get-errors)
- [`cancel_crawl(crawl_id)`](https://docs.firecrawl.dev/api-reference/endpoint/crawl-delete)

Keep the crawl ID. Read the existing crawl or its errors before starting another paid crawl.

Errors include `FirecrawlError`.

[Firecrawl setup](/services/firecrawl)
