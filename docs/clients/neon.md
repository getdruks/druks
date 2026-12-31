---
title: "Neon client"
---

```python
from druks.services.neon import Neon

client = await Neon.get_client()
```

[API reference](https://neon.com/docs/reference/api)

- [`get_project()`](https://neon.com/docs/reference/api/projects/get-project)
- [`list_branches(params=None)`](https://neon.com/docs/reference/api/branches/list-project-branches)
- [`create_branch(body=None)`](https://neon.com/docs/reference/api/branches/create-project-branch)
- [`get_operation(operation_id)`](https://neon.com/docs/reference/api/operations/get-project-operation)
- [`get_connection_uri(branch_id, *, database_name, role_name, pooled=False)`](https://neon.com/docs/reference/api/projects/get-connection-uri)
- [`delete_branch(branch_id)`](https://neon.com/docs/reference/api/branches/delete-project-branch)

Branch operations can finish later. Poll the operation ID. Treat a connection URI as a secret.

Errors include `NeonError`.

[Neon setup](/services/neon)
