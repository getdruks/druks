---
title: "Facebook Pages events"
---

In the Meta App Dashboard, select **Page**. Use `https://<webhook-host>/_external/facebook_pages/events/` and the verify token from the [Facebook Pages card](/services/facebook-pages). Subscribe to **feed**, **messages** and **message_echoes**.

Druks checks signatures and duplicate deliveries as it does for [Instagram](/events/instagram), using the Facebook Pages client secret. Only connected Pages can publish events.

Druks publishes `facebook_pages.message_received` for new text comments and direct messages. It uses the [Instagram event fields](/events/instagram) with these differences.

- `network` is `facebook`, and `account` is the ID of the Page.
  `conversation_key` is `facebook:<page ID>:<person>`.
- For a comment, `message_id` and `comment_id` are both the ID of the comment,
  and `sent_at` is the time of the comment. Meta gives the post as
  `<page ID>_<post ID>`, and `live_post` is `facebook:<post ID>`.
  The direction is `in` when another person comments. When the Page answers
  that [comment](https://developers.facebook.com/documentation/pages-api/comments-mentions),
  the direction is `out`. Druks puts the reply in the conversation of the
  person who wrote the comment.
- For a message, `kind` is `dm`, and `live_post` and `comment_id` are empty.
  For an outgoing message, `direction` is `out` and `person` identifies the recipient. `author_is_bot` is true if the sending app matches the configured Meta app. Another program using the same app also counts.

For `feed`, Druks requires `item: comment` and `verb: add`. Druks skips comments that the Page writes directly on
a post or in reply to its own comments. Druks ignores photos and stickers without text. See the
[webhooks of Pages](https://developers.facebook.com/docs/graph-api/webhooks/getting-started/webhooks-for-pages/).

[Post metrics](/events/meta-results) · [Facebook Pages setup](/services/facebook-pages)
