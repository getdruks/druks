---
title: "Asana client"
---

```python
from druks.services.asana import Asana

client = await Asana.get_client()
```

[API reference](https://developers.asana.com/reference/rest-api-reference)

- [`list_workspaces()`](https://developers.asana.com/reference/getworkspaces)
- [`list_projects(workspace_gid, params=None)`](https://developers.asana.com/reference/getprojectsforworkspace)
- [`list_tasks(project_gid, params=None)`](https://developers.asana.com/reference/gettasksforproject)
- [`create_task(body)`](https://developers.asana.com/reference/createtask)
- [`update_task(task_gid, body)`](https://developers.asana.com/reference/updatetask)
- [`create_comment(task_gid, body)`](https://developers.asana.com/reference/createstoryfortask)

Save the task ID after creation. Retry edits against the same task. Repeating a create or comment can add a duplicate.

Errors include `AsanaError`.

[Asana setup](/services/asana)
