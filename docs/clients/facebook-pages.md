---
title: "Facebook Pages client"
---

```python
from druks.services.facebook_pages import FacebookPages

client = await FacebookPages.get_client()
comment = await client.get_comment(account, comment_id, fields="from")
```

Set `account` to a connected Page ID. Use `reply_to_comment(account, comment_id, text)` for a public reply or `send_private_reply(account, comment_id, text)` for a private message. An unknown Page or refused request raises `MetaError` from `druks.services.meta`.

[`publish_post(account, text, file=None, cover=None)`](/recipes/meta-publish) publishes immediately. The [post metrics watcher](/events/meta-results) calls `list_due_results(position)`.

[Reply to a comment](/recipes/meta-reply-on-facebook) · [Facebook Pages setup](/services/facebook-pages)
