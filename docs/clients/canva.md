---
title: "Canva client"
---

Pass the user’s [connected account](/build/python/oauth#read-a-connection) as `connection`.

```python
from druks.services.canva import Canva

client = await Canva.get_client(connection)
```

[API reference](https://www.canva.dev/docs/apps/rest-apis/reference/)

- [`list_designs(**params)`](https://www.canva.dev/docs/apps/rest-apis/reference/designs/list-designs/)
- [`get_design(design_id)`](https://www.canva.dev/docs/apps/rest-apis/reference/designs/get-design/)
- [`create_design(body)`](https://www.canva.dev/docs/apps/rest-apis/reference/designs/create-design/)
- [`create_export_job(design_id, format)`](https://www.canva.dev/docs/apps/rest-apis/reference/exports/create-design-export-job/)
- [`get_export_job(export_id)`](https://www.canva.dev/docs/apps/rest-apis/reference/exports/get-design-export-job/)

Save the export job ID. Use `get_export_job` to check whether the job succeeded or failed.

Errors include `CanvaError`.

[Canva setup](/services/canva)
