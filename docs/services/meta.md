---
title: "Meta"
description: "Connect a business phone number of the WhatsApp Cloud API or the Instagram accounts of your Facebook Pages, and see what each grant reaches."
---

Druks has two Meta services:

- `whatsapp_cloud` sends WhatsApp messages from one business phone number
  through Meta's official
  [WhatsApp Cloud API](https://developers.facebook.com/documentation/business-messaging/whatsapp/about-the-platform).
  It receives the messages to that number and the statuses of the messages that
  the number sent. It acts with the access token of a system user of your
  business portfolio.
- `instagram` receives the comments and the messages of the Instagram
  professional accounts of your Facebook Pages, and a workflow answers them. It
  acts with the access token of the Page of each account. See
  [Instagram](#instagram).

A service is in an installation when an enabled app uses it or
`[services.<slug>]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

`whatsapp_cloud` is not the WhatsApp of [Chat](/chat#whatsapp). Chat links a
number through WAHA, with the service `waha`, and does not use
`whatsapp_cloud`.

## Connect a phone number

1. In the [App Dashboard](https://developers.facebook.com/apps), create an app
   with the use case **Connect with customers through WhatsApp**, and connect
   it to a WhatsApp Business account. See Meta's
   [Get started](https://developers.facebook.com/documentation/business-messaging/whatsapp/get-started).
2. On the **API Setup** page of the app, copy the **Phone number ID** of the
   number that Druks sends from. Meta gives the account a test number. The test
   number sends only to the numbers on its recipient list on that page. To send
   to anyone, add a business number and register it: see
   [Business phone numbers](https://developers.facebook.com/documentation/business-messaging/whatsapp/business-phone-numbers/phone-numbers).
3. In [Business settings](https://business.facebook.com/settings/), under
   **System users**, add a system user. Assign it the app and the WhatsApp
   Business account.
4. Generate a token of the system user for the app, with the permission
   `whatsapp_business_messaging`. If you choose an expiration, paste a new
   token on the card before the token expires.
5. Paste the token as the API key, and the phone number ID, on the card in
   **Settings → Connections → Services**.

Druks checks the token with
[`GET /<phone-number-id>`](https://developers.facebook.com/documentation/business-messaging/whatsapp/reference/whatsapp-business-phone-number/whatsapp-business-account-phone-number-api),
and the card shows the display number and the verified name of the number.

## What the access token permits

A token with `whatsapp_business_messaging` sends messages from each phone
number of each WhatsApp Business account of the system user, not only from the
number of the card. Druks cannot narrow it for an app, a step, or a request,
because Meta gives no token with less. So `whatsapp_cloud` gives no names for
`access`. Give the system user only the accounts that your apps use.

The card needs no other permission. Meta's guide also adds
`business_management` and `whatsapp_business_management`. The second reads and
changes the account, its numbers, and its templates. Add them only when an app
calls such an endpoint with the token.

A step of an App file that lists `whatsapp_cloud.api_key` in `secrets` holds
the whole reach of the token. The secrets proxy puts in the token only on
requests to `graph.facebook.com`, so the token never enters the box.

## Receive messages and statuses

1. On the card, paste the **App secret** of the app, from **App settings →
   Basic**, and a **Verify token**: a string of your choice. Do this first.
   Meta checks the callback URL when you save it, and Druks answers the check
   only for the verify token of the card.
2. In the App Dashboard, under **Use cases → Customize → Configuration**, set
   the callback URL
   `https://<webhook-host>/_external/whatsapp_cloud/events/` and the same
   verify token.
3. Subscribe to the field **messages**.

Druks checks the `X-Hub-Signature-256` signature of each delivery with the app
secret, and refuses a delivery without a valid one. It publishes the messages
and the statuses of the phone number of the card, and ignores the rest:

- `whatsapp_cloud.message_received`, for each message that a person sends to
  the number. It carries `message_id`, `sender`, `sender_user_id`, `type`,
  `text`, and `message`. `sender` is the phone number of the person, or `null`
  when the person has a username that hides it. `sender_user_id` is the
  [business-scoped user ID](https://developers.facebook.com/documentation/business-messaging/whatsapp/business-scoped-user-ids)
  of the person. `text` is the text of a text message, and `null` for another
  type. `message` is Meta's message as it is: see the
  [messages webhook reference](https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/reference/messages).
- `whatsapp_cloud.message_status_updated`, for each status of a message that
  the number sent: `sent`, `delivered`, `read`, `played`, or `failed`. It
  carries `message_id`, `status`, `recipient`, `recipient_user_id`,
  `error_code`, and `error_details`. `message_id` is the id that Meta gave the
  message when the client sent it. `error_code` and `error_details` are `null`
  unless the status is `failed`.

A workflow of a manifest file starts on these events with `onEvent`: see
[A start by an event](/manifest-files#a-start-by-an-event).

Meta sends a delivery again until Druks accepts it, for up to 7 days. Druks
drops a delivery with the same body as one that it got in the last 24 hours. A
subscriber that must act once on a message keeps its `message_id`. Meta can
send the statuses of a message late and out of order.

## WhatsApp Cloud in a Python app

`WhatsappCloud.get_client()`, from `druks.services.whatsapp_cloud`, gives the
client of the phone number of the card. Its call `send_message(body)` sends
Meta's [message](https://developers.facebook.com/documentation/business-messaging/whatsapp/messages/send-messages)
as it is, with `messaging_product` added. It returns Meta's answer, which holds
the id of the message in `messages`.

- A text, or another free-form message, goes only in the
  [customer service window](https://developers.facebook.com/documentation/business-messaging/whatsapp/messages/send-messages#customer-service-windows):
  the 24 hours after the last message of the person. Outside the window, Meta
  refuses it with the error code `131047`.
- A [template](https://developers.facebook.com/documentation/business-messaging/whatsapp/templates/overview)
  goes at any time. Meta reviews each template that you create in WhatsApp
  Manager, and sends a template only when it is approved. A template that is
  not approved, or a name or a language that Meta does not know, gets the
  error code `132001`.
- `to` names a person by phone number. When a person has no `sender`, name
  them with their `sender_user_id` in `recipient`.

Meta reports an error of a send in its answer, in a later `failed` status of
the message, or in both. When Meta refuses a request, the client raises
`WhatsappCloudError`, from `druks.services.whatsapp_cloud`. It is a `MetaError`,
from `druks.services.meta`. Its message names the request, and Meta's status,
message, and details. See the
[error codes](https://developers.facebook.com/documentation/business-messaging/whatsapp/support/error-codes).

Meta takes no idempotency key. A send that runs again sends the message again.
So send in a step of its own with no `retries`.

The client sends each request once, so an error of Meta's
[throughput](https://developers.facebook.com/documentation/business-messaging/whatsapp/throughput)
or rate limits raises `WhatsappCloudError` too. A number sends up to 80
messages a second by default. A business portfolio also has a
[messaging limit](https://developers.facebook.com/documentation/business-messaging/whatsapp/messaging-limits):
the number of people that it can message outside a customer service window in
24 hours.

The client calls version `v27.0` of the Graph API.

## Instagram

`instagram` covers the Instagram professional accounts that are linked to the
Facebook Pages of one person. Druks receives their comments and their messages,
and a workflow answers a comment in public or in a private message. The grant
belongs to the installation, not to a person, so nobody signs in for a run.

### Connect the Instagram accounts

1. Link each Instagram professional account to a Facebook Page. See Meta's
   [Instagram API with Facebook Login](https://developers.facebook.com/documentation/instagram-platform/instagram-api-with-facebook-login).
   An account with no Page cannot connect.
2. In your Meta app, add the redirect URL of Facebook Login: the address of the
   dashboard, then `/api/oauth/callback`.
3. On the Instagram card in **Settings → Connections → Services**, paste the
   **App ID** of the app as the client ID, its **App secret** from **App
   settings → Basic** as the client secret, and a **Verify token**: a string of
   your choice.
4. Click **Install**. Sign in to Facebook as a person who manages each Page. In
   the window of Meta, pick the Pages and the Instagram accounts, and allow the
   access.

The install asks for these permissions:

- `instagram_basic` reads the account.
- `instagram_manage_comments` receives and reads the comments, and answers
  them in public and in private.
- `instagram_manage_messages` receives the messages.
- `pages_show_list` lists the Pages of the person.
- `pages_read_engagement` reads the content of each Page. Meta needs it for the
  comments and for the answers.
- `pages_manage_metadata` subscribes the Meta app to each Page.

After the sign-in, Druks lists the
[Pages of the person](https://developers.facebook.com/docs/graph-api/reference/user/accounts/),
with the tasks of the person on each Page. It keeps each Page on which the
person has the task `MANAGE` and that has a linked Instagram account. Meta also
lists a Page whose insights alone the person reads, and Druks skips that Page.
Druks then subscribes the Meta app to each Page that it keeps, with
[`POST /<page ID>/subscribed_apps`](https://developers.facebook.com/documentation/instagram-platform/webhooks/setup)
and the token of the Page. Without the subscription, Meta sends nothing. When
no Page is left, or Meta refuses a subscription, the install fails, and Druks
keeps no grant.

The card shows the ID of each Instagram account that it covers. A new install
replaces them. **Disconnect** on the card ends the grant in Druks, not in Meta.

### What the Instagram grant permits

The grant is the access token of the Page of each account of the card. A token
reaches its own Page and the Instagram account that is linked to it, with the
permissions above. It does not end. Druks does not keep the token of the person
who installed, which reaches each Page that the person granted to the Meta app.
See
[Long-lived access tokens](https://developers.facebook.com/docs/facebook-login/guides/access-tokens/get-long-lived).

### Receive comments and messages

In the App Dashboard, set the callback URL
`https://<webhook-host>/_external/instagram/events/` for the object
**Instagram**, with the verify token of the card. Meta checks the callback URL
when you save it, and Druks answers the check only for the verify token of the
card. Subscribe to the fields **comments** and **messages**.

Druks checks the `X-Hub-Signature-256` signature of each delivery with the
client secret of the card, and refuses a delivery without a valid one with
HTTP 401. The delivery ID is the first 16 hex characters of the SHA-256 of the
body. Druks drops a body that it got in the last 24 hours, so a delivery that
Meta sends again publishes nothing. One delivery can hold the events of each
account of the Meta app. Druks ignores the events of an account that the card
does not cover.

Druks publishes `instagram.message_received` for each comment and each message
of the account:

| Field | Value |
| --- | --- |
| `conversation_key` | `instagram:<account>:<person>` |
| `message_id` | The ID that Meta gives the comment or the message |
| `network` | `instagram` |
| `account` | The ID of the Instagram account |
| `person` | The ID of the other person |
| `direction` | `in`, or `out` for a message that the account sent |
| `kind` | `comment` or `dm` |
| `text` | The text of the comment or the message |
| `sent_at` | The time of the comment or the message |
| `live_post` | `instagram:` and the ID of the post of a comment, such as `instagram:17918195224117851`. Empty for a message. |
| `comment_id` | The ID of the comment, to answer it. Empty for a message. |

Meta's notification of a comment has no time of the comment, so Druks reads the
`timestamp` of the comment from Meta. A comment that the account wrote
publishes nothing. Meta also sends each message that the account sends. Druks
publishes it with the direction `out`, and `person` is the person who gets it.
A comment or a message with no text, such as a GIF or a photo alone, publishes
nothing. See the
[webhooks of Instagram](https://developers.facebook.com/documentation/instagram-platform/webhooks).
A workflow starts on the event with `onEvent`. See
[A start by an event](/manifest-files#a-start-by-an-event).

### Answer a comment from a step

A step of a workflow answers a comment with a call of the client, with the grant
of the install. It needs no box and no sign-in:

```yaml
apiVersion: druks/v1
kind: Workflow
name: answer-a-comment
runs:
  onEvent:
    instagram.message_received: {}
inputs:
  - {name: account, type: text, optional: true}
  - {name: comment_id, type: text, optional: true}
steps:
  - name: send_private
    needs: [comment_id]
    call: instagram.send_private_reply
    with:
      account: "{{ workflow.account }}"
      comment_id: "{{ workflow.comment_id }}"
      text: "Thanks! We sent you the prices in a message."
    outputs:
      - {name: message_id, type: text}
```

- `send_private_reply(account, comment_id, text)` sends `text` in a message to
  the person who wrote the comment, as a
  [private reply](https://developers.facebook.com/documentation/instagram-platform/private-replies).
- `reply_to_comment(account, comment_id, text)` answers the comment with the
  comment `text`, as a
  [reply](https://developers.facebook.com/documentation/instagram-platform/comment-moderation).

Each call gives the ID that Meta gives the message or the reply as
`message_id`. `account` must be an account of the card. Else the run fails
before Druks sends a request. When Meta refuses the answer, for example because
the comment is older than seven days, the run fails with the reason of Meta.
Druks does not check Meta's rules itself. See
[A step that calls a client](/manifest-files#a-step-that-calls-a-client).

### Instagram in a Python app

`Instagram.get_client()`, from `druks.services.instagram`, gives the client of
the accounts of the card, with the grant of the install. Its calls are
`send_private_reply` and `reply_to_comment`, as above. When Meta refuses a
request, or the account is not an account of the card, the client raises
`MetaError`, from `druks.services.meta`. Its message names the request, and
Meta's status, message, and details.

Meta takes no idempotency key. An answer that runs again sends it again. The
client calls version `v27.0` of the Graph API.
