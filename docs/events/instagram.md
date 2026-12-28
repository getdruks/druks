---
title: "Instagram events"
---

In the Meta App Dashboard, select **Instagram**. Use `https://<webhook-host>/_external/instagram/events/` and the verify token from the [Instagram card](/services/instagram). Meta checks the URL when you save it. Subscribe to **comments** and **messages**.

Druks verifies `X-Hub-Signature-256` with the card’s client secret and returns HTTP 401 for invalid signatures. The first 16 hex characters of the body’s SHA-256 hash identify the delivery. Druks ignores duplicate bodies for 24 hours and skips accounts outside the connection.

For `instagram.result_due`, see [post metrics](/events/meta-results).

## Message fields

Druks publishes `instagram.message_received` for text comments and direct messages. Photos or GIFs without text produce no event.

| Field | Value |
| --- | --- |
| `conversation_key` | `instagram:<account>:<person>` |
| `message_id` | The ID that Meta gives the comment or the message |
| `network` | `instagram` |
| `account` | The ID of the Instagram account |
| `person` | The ID of the other person |
| `direction` | `in` when the other person writes. `out` when the account answers a comment or sends a message. |
| `author_is_bot` | True for a recognized bot reply. See [timing](#include-bot-replies). |
| `kind` | `comment` or `dm` |
| `text` | The text of the comment or the message |
| `sent_at` | The time of the comment or the message |
| `live_post` | `instagram:` and the ID of the post of a comment, such as `instagram:17918195224117851`. Empty for a message. |
| `comment_id` | The ID of the comment or reply. Empty for a message. |

## Identify the conversation

Druks reads the comment’s `timestamp` from Meta. When the account replies, Druks looks up the [original comment](https://developers.facebook.com/documentation/instagram-platform/instagram-graph-api/reference/ig-comment). It uses the original author’s ID for `person` and `conversation_key`, while the event carries the reply’s ID, text and time.

Druks ignores comments the account posts directly on a post or in reply to itself. For an outgoing direct message, `person` identifies the recipient.

## Include bot replies

Set `includeBots: true` in the [workflow trigger](/build/yaml/events). Druks recognizes its own replies by the IDs Meta returns to the sending step. If the event arrives first, `author_is_bot` is still false.
