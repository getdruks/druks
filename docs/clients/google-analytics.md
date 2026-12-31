---
title: "Google Analytics client"
---

Pass the user’s [connected account](/build/python/oauth#read-a-connection) as `connection`.

```python
from druks.services.google_analytics import GoogleAnalytics

client = await GoogleAnalytics.get_client(connection)
```

[API reference](https://developers.google.com/analytics/devguides/reporting/data/v1/rest)

- `run_report(property_id, body)`
- `run_realtime_report(property_id, body)`
- `get_metadata(property_id)`

Use `get_metadata` to find metric and dimension names for a property. Choose the realtime report for recent activity.

[Google setup](/services/google)
