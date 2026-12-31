---
title: "TikTok client"
---

```python
from druks.services.tiktok import Tiktok

client = await Tiktok.get_client()
comment = await client.get_comment(account, post_id, comment_id)
```

Use the business ID as `account`. Send public replies with `reply_to_comment(account, post_id, comment_id, text)` or private replies with `send_private_reply(account, comment_id, text)`.

`get_comment` returns `None` when the post has no matching comment. `owner` is true when the account wrote it. A rejected request raises `TiktokError` with TikTok’s code and message.

[Reply to a comment](/recipes/tiktok-reply-to-a-comment) · [TikTok setup](/services/tiktok)
