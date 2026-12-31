---
title: "WordPress client"
---

```python
from druks.services.wordpress import Wordpress

client = await Wordpress.get_client()
```

- [`list_posts(params=None)`](https://developer.wordpress.org/rest-api/reference/posts/#list-posts)
- [`get_post(post_id, params=None)`](https://developer.wordpress.org/rest-api/reference/posts/#retrieve-a-post)
- [`create_draft(fields)`](https://developer.wordpress.org/rest-api/reference/posts/#create-a-post)
- [`update_draft(post_id, fields)`](https://developer.wordpress.org/rest-api/reference/posts/#update-a-post)
- [`upload_media(filename, content)`](https://developer.wordpress.org/rest-api/reference/media/#create-a-media-item)
- [`publish_post(post_id)`](https://developer.wordpress.org/rest-api/reference/posts/#update-a-post)

Create a draft first. Keep its ID for edits and publish that same post.

Errors include `WordpressError`.

[WordPress setup](/services/wordpress)
