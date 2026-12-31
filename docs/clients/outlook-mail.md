---
title: "Outlook Mail client"
---

Pass the user’s [connected account](/build/python/oauth#read-a-connection) as `connection`.

```python
from druks.services.outlook_mail import OutlookMail

client = await OutlookMail.get_client(connection)
```

[API reference](https://learn.microsoft.com/en-us/graph/api/resources/mail-api-overview)

- `list_messages(folder, params=None)`
- [`list_message_changes(folder, params=None)`](https://learn.microsoft.com/en-us/graph/api/message-delta)
- `get_next_page(next_link)`
- `list_new_messages(position, *, folder="Inbox")`
- `get_message(message_id)`
- `create_reply(message_id, body)`
- `send_draft(draft_id)`

Pass `@odata.nextLink` to `get_next_page` for more results. Create the reply as a draft. Check its status before repeating a send.

[Microsoft setup](/services/microsoft)
