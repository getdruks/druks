---
title: "TikTok events"
---

Set a [public HTTPS address](/operate/network). Register `https://<webhook-host>/_external/tiktok/events/` for `COMMENT` and `DIRECT_MESSAGE` in your TikTok app. See
[Subscribe to TikTok account Webhook events](https://business-api.tiktok.com/portal/docs/subscribe-to-tiktok-account-webhook-events-via-webhooks-api/v1.3)
and
[Subscribe to Business Messaging Webhook events](https://business-api.tiktok.com/portal/docs/subscribe-to-business-messaging-webhook-events-via-webhooks-api/v1.3).

Druks checks the `TikTok-Signature` header of each delivery: the HMAC-SHA256 of
its time, a dot and the body, with the secret of the app. It refuses with HTTP
401 a delivery without a valid signature, and a delivery that TikTok signed
more than five minutes before. See
[Webhook verification](https://business-api.tiktok.com/portal/docs/webhook-verification/v1.3).

Druks publishes up to two events per comment for the connected account.

- `tiktok.comment_received`, for a new comment: TikTok's
  [`comment.update`](https://business-api.tiktok.com/portal/docs/comment-update-event/v1.3).
  TikTok names its author by an ID that is not the ID of the account, so Druks
  reads the comment to learn whether the account wrote it. When the account
  replies, Druks reads the author of the
  [comment](https://business-api.tiktok.com/portal/docs/get-comments-on-an-owned-video/v1.3)
  that it answered. Druks puts the reply in the conversation of that person.
  Druks skips comments that the account writes directly on a post or in reply
  to its own comments. A comment that its author deleted before Druks reads it
  publishes nothing. A deletion and a change of the visibility of a comment
  publish nothing.
- `tiktok.high_intent_comment_received`, when TikTok marks a comment as high
  intent: TikTok's `im_receive_high_intent_comment`. Only this event supports a private reply. A comment that the account wrote publishes nothing.

Druks ignores other accounts that authorized the same TikTok app.

| Field | Value |
| --- | --- |
| `conversation_key` | `tiktok:<account>:<person>` |
| `message_id` | The ID of the comment |
| `network` | `tiktok` |
| `account` | The business ID of the account |
| `person` | The `unique_identifier` of the other person |
| `direction` | `in` when another person comments. `out` when the account replies. A high-intent event always has `in`. |
| `author_is_bot` | True when a step of Druks sent the comment with `reply_to_comment`. False when a person wrote it. Only on `tiktok.comment_received`. |
| `kind` | `comment` |
| `text` | The text of the comment |
| `sent_at` | The time of the event, as TikTok gives it |
| `live_post` | `tiktok:` and the ID of the post. Only on `tiktok.comment_received`. |
| `post_id` | The ID of the post. Only on `tiktok.comment_received`. |
| `comment_id` | The ID of the comment |

TikTok's high-intent event names no post, so `tiktok.high_intent_comment_received`
has none. Both events about one comment have the same `comment_id`.

To receive bot events, set `includeBots: true` in [the workflow trigger](/build/yaml/events).

Druks ignores repeated events for 24 hours per account, unless [a subscriber failed](/fix/webhooks#a-subscriber-fails). If Druks cannot read a comment from TikTok, it returns an error so TikTok can retry.

[TikTok setup](/services/tiktok)
