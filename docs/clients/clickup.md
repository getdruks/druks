---
title: "ClickUp client"
---

```python
from druks.services.clickup import Clickup

client = await Clickup.get_client()
```

[API reference](https://developer.clickup.com/reference)

- [`list_workspaces()`](https://developer.clickup.com/reference/getauthorizedteams)
- [`list_spaces(workspace_id)`](https://developer.clickup.com/reference/getspaces)
- [`list_folders(space_id)`](https://developer.clickup.com/reference/getfolders)
- [`list_lists(folder_id)`](https://developer.clickup.com/reference/getlists)
- [`list_folderless_lists(space_id)`](https://developer.clickup.com/reference/getfolderlesslists)
- [`get_list(list_id)`](https://developer.clickup.com/reference/getlist)
- [`list_custom_fields(list_id)`](https://developer.clickup.com/reference/getaccessiblecustomfields)
- [`list_tasks(list_id, params=None)`](https://developer.clickup.com/reference/gettasks)
- [`get_task(task_id)`](https://developer.clickup.com/reference/gettask)
- [`create_task(list_id, body)`](https://developer.clickup.com/reference/createtask)
- [`update_task(task_id, body)`](https://developer.clickup.com/reference/updatetask)
- [`set_custom_field_value(task_id, field_id, body)`](https://developer.clickup.com/reference/setcustomfieldvalue)
- [`create_task_comment(task_id, body)`](https://developer.clickup.com/reference/createtaskcomment)

Use a list ID to create a task. Write custom fields with `set_custom_field_value`.

Errors include `ClickupError`.

[ClickUp setup](/services/clickup)
