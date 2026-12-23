---
title: "TikTok"
description: "Connect your TikTok account, receive the comments on its posts, and answer them."
---

Druks has one TikTok service: `tiktok`. It receives the comments that people
write on the posts of your TikTok account, and a step can answer a comment. It
acts with the grant of the account, through a developer app of the
[TikTok API for Business](https://business-api.tiktok.com/portal) of your own.
TikTok sends its events straight to the webhook of Druks.

It is in an installation when an enabled app uses it or `[services.tiktok]` in
`druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks). When no app uses it, add
this table, then restart Druks.

```toml
[services.tiktok]
enabled = true
```

## What TikTok must approve

- The developer app needs the **TikTok Accounts** permission, with these
  scopes: `user.info.basic`, `comment.list`, `comment.list.manage`,
  `message.list.read` and `message.list.send`. The install asks for each of
  them. See
  [Authorization](https://business-api.tiktok.com/portal/docs/accounts-api-authorization/v1.3).
- A private reply and the high-intent event need the **Business Messaging**
  permission. TikTok gives it only after its data security reviews, and not for
  an account of the European Economic Area, Switzerland or the UK. See
  [Access to Business Messaging API](https://business-api.tiktok.com/portal/docs/access-to-business-messaging-api/v1.3).
- TikTok sends the high-intent event only for an account that has
  Comment-to-Message on. TikTok decides which accounts can turn it on. See
  [Enable or disable Comment-to-Message](https://business-api.tiktok.com/portal/docs/enable-or-disable-comment-to-message-for-a-business-account/v1.3).

## Connect the account

1. In [My Apps](https://ads.tiktok.com/marketing_api/apps/), open your app. Add
   the TikTok account holder redirect URL
   `https://<dashboard-host>/api/oauth/callback/`. TikTok takes only an address
   that ends with a slash.
2. On the TikTok card in **Settings → Connections → Services**, paste the
   **App ID** of the app as the Client ID, and its **Secret** as the Client
   secret.
3. Save the card.
4. Click **Install** on the card. Sign in to TikTok as the account, and allow
   the access.

The install keeps the business ID of the account on the card: the ID that
TikTok gives your app for the account, the `open_id` of its grant. A new
install as another account replaces it.

An access token of TikTok is valid for one day, and Druks renews it with the
refresh token of the grant. The refresh token is valid for one year. Click
**Install** again before it ends. See
[Authentication](https://business-api.tiktok.com/portal/docs/accounts-api-authentication/v1.3).
**Disconnect** on the card ends the grant in Druks, not in TikTok.

## Receive comments

Register the address `https://<webhook-host>/_external/tiktok/events/` of
Druks for the event types `COMMENT` and `DIRECT_MESSAGE` of your app. TikTok
takes only a public HTTPS address, so set `urls.webhook_host`, or
`urls.endpoint`, to it first. See
[Subscribe to TikTok account Webhook events](https://business-api.tiktok.com/portal/docs/subscribe-to-tiktok-account-webhook-events-via-webhooks-api/v1.3)
and
[Subscribe to Business Messaging Webhook events](https://business-api.tiktok.com/portal/docs/subscribe-to-business-messaging-webhook-events-via-webhooks-api/v1.3).

Druks checks the `TikTok-Signature` header of each delivery: the HMAC-SHA256 of
its time, a dot and the body, with the secret of the app. It refuses with HTTP
401 a delivery without a valid signature, and a delivery that TikTok signed
more than five minutes before. See
[Webhook verification](https://business-api.tiktok.com/portal/docs/webhook-verification/v1.3).

TikTok sends up to two events about one comment, and Druks publishes one event
for each, for the account of the card:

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
  intent: TikTok's `im_receive_high_intent_comment`. Only such a comment takes
  a private reply. A comment that the account wrote publishes nothing.

TikTok sends each event of each account that approved the app. An event of
another account publishes nothing.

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

A workflow starts on the event with `onEvent`. An entry takes an event that
has `author_is_bot: true` only with `includeBots: true`. See
[A start by an event](/manifest-files#a-start-by-an-event).

TikTok can send an event more than once. Druks claims each event of each
account for 24 hours, so an event that TikTok sends again publishes nothing.
When Druks cannot read TikTok, it answers the delivery with an error, and
TikTok sends it again. Druks releases the claim of a delivery that fails, so
the next attempt publishes its comment.

## Answer a comment from a step

A step of a workflow calls a reply of the client, with the grant of the
install. It needs no box and no secret:

```yaml
apiVersion: druks/v1
kind: Workflow
name: answer-a-comment
runs:
  onEvent:
    tiktok.high_intent_comment_received: {}
inputs:
  - {name: account, type: text}
  - {name: comment_id, type: text}
steps:
  - name: answer_in_private
    call: tiktok.send_private_reply
    with:
      account: "{{ workflow.account }}"
      comment_id: "{{ workflow.comment_id }}"
      text: We sent you the price list.
    outputs:
      - {name: reply_id, type: text}
```

- `send_private_reply(account, comment_id, text)` sends `text` to the author of
  the comment in a direct message. TikTok takes it only for a high-intent
  comment. See
  [Send a message to a conversation](https://business-api.tiktok.com/portal/docs/send-a-message-to-a-conversation/v1.3).
  The step gets the ID of the message as `reply_id`.
- `reply_to_comment(account, post_id, comment_id, text)` answers the comment in
  public, on its post. TikTok names a comment only with its post, so the step
  gives the `post_id` of `tiktok.comment_received`. See
  [Reply to an existing comment on an owned video](https://business-api.tiktok.com/portal/docs/reply-to-an-existing-comment-on-an-owned-video/v1.3).
  The step gets the ID of the reply as `reply_id`.

`account` is the business ID of the account, as each event gives it. When TikTok
refuses a reply, for example because the comment is older than TikTok allows,
the run fails with the code and the message of TikTok. Druks does not check
the rules of TikTok first. When Druks gets no answer of TikTok that it can
read, TikTok may have sent the reply, so look in TikTok before you retry the
run. See
[A step that calls a client](/manifest-files#a-step-that-calls-a-client).

## What the grant permits

The grant acts as the TikTok account. With its scopes it can read the profile
of the account, read and manage the comments on its posts, and read and send
direct messages. Druks uses it only to read a comment and to send the two
replies. `tiktok` has no host, so no step of an App file holds the
grant, and `tiktok` gives no names for `access`.

## TikTok in a Python app

`Tiktok.get_client()`, from `druks.services.tiktok`, gives the client of the
grant. Besides the two replies, `get_comment(account, post_id, comment_id)`
reads one comment of a post. When TikTok refuses a
request, the client raises `TiktokError`, from `druks.services.tiktok`, with
the code and the message of TikTok.
