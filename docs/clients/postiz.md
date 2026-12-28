---
title: "Postiz client"
---

```python
from druks.services.postiz import Postiz

client = await Postiz.get_client()
```

[API reference](https://docs.postiz.com/public-api)

- `get_me()`
- `list_integrations()`
- `create_connect_link(integration, redirect_url="")`
- `upload(name, content, content_type=None)`
- `create_post(post)`
- `get_channel(channel_id)`
- `list_posts(start_date, end_date)`
- `upload_file(file)`
- `create_draft(channel_id, text, media_id="", media_path="", cover_path="", title="", publish_at="")`
- `get_post(post_id)`
- `schedule_post(post_id)`
- `list_due_results(position, *, hours=(48, 168))`
- `delete_post(post_id)`
- `get_post_analytics(post_id)`

Use the network name, such as `linkedin`, for `create_connect_link`. Use the channel ID for drafts. Save `post_id` and check its state before scheduling again.

**`delete_post` deletes the entire group of posts.**

Errors include `PostizError`.

[Postiz setup](/services/postiz)
