---
title: "Vercel client"
---

```python
from druks.services.vercel import Vercel

client = await Vercel.get_client()
```

[API reference](https://vercel.com/docs/rest-api)

- [`list_projects(params=None)`](https://vercel.com/docs/rest-api/projects/retrieve-a-list-of-projects)
- [`list_deployments(project_id, params=None)`](https://vercel.com/docs/rest-api/deployments/list-deployments)
- [`get_deployment(deployment_id)`](https://vercel.com/docs/rest-api/deployments/get-a-deployment-by-id-or-url)
- [`list_deployment_events(deployment_id, params=None)`](https://vercel.com/docs/rest-api/deployments/get-deployment-events)
- [`create_preview_deployment(project_id, git_source, *, meta=None)`](https://vercel.com/docs/rest-api/deployments/create-a-new-deployment)
- [`cancel_deployment(deployment_id)`](https://vercel.com/docs/rest-api/deployments/cancel-a-deployment)

Check the team and deployment ID before you cancel. Creating another preview starts a new deployment.

Errors include `VercelError`.

[Vercel setup](/services/vercel)
