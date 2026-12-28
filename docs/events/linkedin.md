---
title: "LinkedIn events"
---

Druks checks the `X-LI-Signature` header of each delivery: the HMAC-SHA256 of
`hmacsha256=` and the body, with the client secret of the card. It refuses a
delivery without a valid signature with HTTP 401.

A delivery holds up to 10 notifications. Druks reads the comment of each
`COMMENT` and `ADMIN_COMMENT` notification of the Page of the card with the
[Comments API](https://learn.microsoft.com/en-us/linkedin/marketing/community-management/shares/comments-api).
Druks publishes `linkedin.comment_received` for a `COMMENT` from another
member or Page. For both actions, Druks also publishes replies from your Page.
Druks reads the author of the comment that your Page answered. It puts the
reply in the conversation of that author. Druks skips comments that your Page
writes directly on a post or in reply to its own comments. LinkedIn notifies
only the comments on public posts.

| Field | Value |
| --- | --- |
| `conversation_key` | `linkedin:<account>:<person>` |
| `message_id` | The ID of the comment |
| `network` | `linkedin` |
| `account` | The organization ID of the Page |
| `person` | The ID of the other member or Page, such as `f49f2kf0` for `urn:li:person:f49f2kf0` |
| `direction` | `in` when another member or Page comments. `out` when your Page replies. |
| `kind` | `comment` |
| `text` | The text of the comment |
| `sent_at` | The time of the comment or reply |
| `live_post` | `linkedin:` and the URN of the share, such as `linkedin:urn:li:share:123`. Empty when LinkedIn leaves out the share. |
| `comment_id` | The ID of the comment |

To run a workflow, use [`runs.onEvent`](/build/yaml/events).

LinkedIn can send the same notification in multiple deliveries. Druks skips repeated notifications for 24 hours. It skips deleted comments. If another comment cannot load, LinkedIn retries the delivery. Python subscribers can receive the same comment again, so make their actions safe to repeat. A YAML workflow starts when the delivery succeeds.

[LinkedIn setup](/services/linkedin)
