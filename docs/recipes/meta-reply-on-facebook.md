---
title: "Meta · Reply on Facebook"
---

Use the [Facebook Pages connection](/services/facebook-pages) to reply as a Page. In the [Instagram example](/recipes/meta-reply-on-instagram), change the event to [`facebook_pages.message_received`](/events/facebook-pages) and the call to one of these methods.

- `facebook_pages.send_private_reply(account, comment_id, text)` sends a [Messenger reply](https://developers.facebook.com/docs/messenger-platform/discovery/private-replies) to the person who commented.
- `facebook_pages.reply_to_comment(account, comment_id, text)` publishes a [public reply](https://developers.facebook.com/docs/graph-api/reference/object/comments/).

Use the connected Page ID as `account`. Each call returns `message_id`. Check the thread before retrying an interrupted send.
