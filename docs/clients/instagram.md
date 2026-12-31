---
title: "Instagram client"
---

```python
from druks.services.instagram import Instagram

client = await Instagram.get_client()
comment = await client.get_comment(account, comment_id, fields="timestamp,from")
```

Set `account` to the connected Instagram account ID. Use `reply_to_comment(account, comment_id, text)` for public replies and `send_private_reply(account, comment_id, text)` for private messages. An unknown account or refused request raises `MetaError` from `druks.services.meta`. A repeated send can post the reply twice.

[`publish_post(account, text, file, cover=None)`](/recipes/meta-publish) publishes immediately. The [post metrics watcher](/events/meta-results) calls `list_due_results(position)`.

[Reply to a comment](/recipes/meta-reply-on-instagram) · [Instagram setup](/services/instagram)
