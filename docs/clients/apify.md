---
title: "Apify client"
---

```python
from druks.services.apify import Apify

client = await Apify.get_client()
```

[API reference](https://docs.apify.com/api/v2)

- [`start_run(actor_id, run_input, params=None)`](https://docs.apify.com/api/v2/actors-runs-post)
- [`get_run(run_id)`](https://docs.apify.com/api/v2/actor-run-get)
- [`abort_run(run_id)`](https://docs.apify.com/api/v2/actor-run-abort-post)
- [`list_dataset_items(dataset_id, params=None)`](https://docs.apify.com/api/v2/dataset-items-get)

Save the run ID. Poll that run before you start another paid run. Read dataset pages after the run finishes.

Errors include `ApifyError`.

[Apify setup](/services/apify)
