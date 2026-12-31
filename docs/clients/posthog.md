---
title: "PostHog client"
---

```python
from druks.services.posthog import Posthog

client = await Posthog.get_client()
```

[API reference](https://posthog.com/docs/api)

- `get_project()`
- [`list_insights(params=None)`](https://posthog.com/docs/api/insights)
- [`query(query, *, refresh="blocking")`](https://posthog.com/docs/api/queries)
- `get_query_status(query_id)`

The client uses the project and host on the card. For an asynchronous query, read its status before submitting another.

Errors include `PosthogError`.

[PostHog setup](/services/posthog)
