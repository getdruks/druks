---
title: "Gmail client"
---

Pass the user’s [connected account](/build/python/oauth#read-a-connection) as `connection`.

```python
from druks.services.gmail import Gmail

client = await Gmail.get_client(connection)
```

[API reference](https://developers.google.com/workspace/gmail/api/reference/rest)

- [`list_changes(position, *, kind, label=None, limit=50)`](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.history/list)
- `list_new_messages(position, *, label=None)`
- `get_message(message_id, *, has_body=True)`
- [`get_thread(thread_id)`](/recipes/google-read-a-thread)
- [`send_message(to, subject, body, *, cc=None, attachment=None, thread_id=None, has_signature=False)`](/recipes/google-send-an-email)
- `get_label_id(label)`

`list_new_messages` returns the next position and [newly received mail](/recipes/google-watch-gmail). Pass `label="INBOX"` to limit it to the Inbox. An explicit label replaces the default exclusions.

Call `list_changes` with `position=None` and a `kind` such as `"messageAdded"` to get a starting position and no messages. Save the returned position for the next poll. Use `get_message` to read the body.

`get_message` and `get_thread` return `None` for a deleted item. The corresponding YAML steps fail. API errors can raise `GoogleError`.

[Google setup](/services/google)
