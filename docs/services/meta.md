---
title: "Meta"
description: "Connect a business phone number of the WhatsApp Cloud API, your Facebook Pages, or the Instagram accounts of your Pages, and see what each grant reaches."
---

Druks has three Meta services:

- `whatsapp_cloud` sends WhatsApp messages from one business phone number
  through Meta's official
  [WhatsApp Cloud API](https://developers.facebook.com/documentation/business-messaging/whatsapp/about-the-platform).
  It receives the messages to that number and the statuses of the messages that
  the number sent. It acts with the access token of a system user of your
  business portfolio.
- `instagram` receives the comments and the messages of the Instagram
  professional accounts of your Facebook Pages, and a workflow answers them. A
  workflow also publishes posts there, and Druks reads their figures. It
  acts with the access token of the Page of each account. See
  [Instagram](#instagram).
- `facebook_pages` receives the comments on the posts of your Facebook Pages
  and their messages in Messenger, and a workflow answers them. A workflow also
  publishes posts there, and Druks reads their figures. It acts with
  the access token of each Page. See [Facebook Pages](#facebook-pages).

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
   **Settings → Connections**.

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

## Preview a post before approval

Druks can draw a post of a Facebook Page and of an Instagram account. The
drawing takes three inputs: `text`, a `text` or `markdown` field, and `file`
and `cover`, each a `file` field. Put
[`preview`](/manifest-files#a-preview-of-each-account) on the field that holds
the Pages or the Instagram accounts, and name the fields of the record that
fill each input.

```yaml
- name: pages
  type: facebook_pages
  many: true
  preview: {text: [text], file: [file], cover: [cover]}
- name: profiles
  type: instagram
  many: true
  preview: {text: [instagram_text, text], file: [file], cover: [cover]}
```

Here a post on Instagram shows `instagram_text` when the row has one, and
`text` when it has none.

The add form and the question of an approval then have one tab for each
account. The tab shows the exact text without Markdown formatting, and the
picture or the video. Only a video shows its cover. The tab shows no time,
because a step can publish later than a time that the row holds.

The tab shows the fields that you name, not what your publish step sends.
Give the step the same fields in `with`. A text that only the step adds, such
as a link with a tag, is not in the tab. Keep such a text in a field of its
own and include the field in `ask`, so that the question shows it beside the
post.

Instagram takes only a JPEG picture or an MP4 or MOV video. To end a run
before the question when the file is of another type, write a step with
`fail`:

```yaml
- name: require_instagram_file
  needs: [profiles, file]
  when: "{{ record.file.content_type not in ['image/jpeg', 'video/mp4', 'video/quicktime'] }}"
  fail: "Instagram takes a JPEG picture or an MP4 or MOV video. Replace the file."
```

## Instagram

`instagram` covers the Instagram professional accounts that are linked to the
Facebook Pages of one person. Druks receives their comments and their messages,
and a workflow answers a comment in public or in a private message. A workflow
publishes posts, and Druks reads the figures of each post. The grant
belongs to the installation, not to a person, so nobody signs in for a run.

### Connect the Instagram accounts

1. Link each Instagram professional account to a Facebook Page. See Meta's
   [Instagram API with Facebook Login](https://developers.facebook.com/documentation/instagram-platform/instagram-api-with-facebook-login).
   An account with no Page cannot connect.
2. In your Meta app, add the redirect URL of Facebook Login: the address of the
   dashboard, then `/api/oauth/callback`.
3. On the Instagram card in **Settings → Connections**, paste the
   **App ID** of the app as the client ID, its **App secret** from **App
   settings → Basic** as the client secret, and a **Verify token**: a string of
   your choice.
4. Select **Continue to Instagram**. Sign in to Facebook as a person who manages
   each Page. In the window of Meta, pick the Pages and the Instagram accounts, and allow the
   access.

The install asks for these permissions:

- `instagram_basic` reads the account.
- `instagram_manage_comments` receives and reads the comments, and answers
  them in public and in private.
- `instagram_manage_messages` receives the messages.
- `instagram_content_publish` publishes posts on the account.
- `instagram_manage_insights` reads the insights of the account and its posts.
- `pages_show_list` lists the Pages of the person.
- `business_management` adds the Pages that a business portfolio owns to that
  list.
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

The card shows each Instagram username. A field of type `instagram` holds
[one of these accounts](/manifest-files#a-service-that-lists-accounts):

```yaml
records:
  - name: Brand
    fields:
      - {name: name, type: text, key: true}
      - {name: instagram, type: instagram, many: true, editable: true}
```

If the card shows an ID, install the service again to get the username.
**Disconnect** on the card ends the grant in Druks, not in Meta.

### What the Instagram grant permits

The grant lets a workflow publish pictures and reels on each account of the
card.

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
| `direction` | `in` when the other person writes. `out` when the account answers a comment or sends a message. |
| `author_is_bot` | True when a step of Druks sent the comment or the message with `reply_to_comment` or `send_private_reply`. False when a person wrote it. |
| `kind` | `comment` or `dm` |
| `text` | The text of the comment or the message |
| `sent_at` | The time of the comment or the message |
| `live_post` | `instagram:` and the ID of the post of a comment, such as `instagram:17918195224117851`. Empty for a message. |
| `comment_id` | The ID of the comment or reply. Empty for a message. |

Meta's notification of a comment has no time of the comment, so Druks reads the
`timestamp` of the comment from Meta. When the account answers a comment,
Druks reads the author of the
[comment](https://developers.facebook.com/documentation/instagram-platform/instagram-graph-api/reference/ig-comment)
that it answered. Druks uses the ID of that author for `person` and in
`conversation_key`. The event keeps the ID, text and time of the reply.
Druks skips comments that the account writes directly on a post or in reply
to its own comments.

Meta also sends each message that the account sends. Druks publishes it with
the direction `out`, and `person` is the person who gets it.
A comment or a message with no text, such as a GIF or a photo alone, publishes
nothing. See the
[webhooks of Instagram](https://developers.facebook.com/documentation/instagram-platform/webhooks).
A workflow starts on the event with `onEvent`. An entry takes an event that
has `author_is_bot: true` only with `includeBots: true`. See
[A start by an event](/manifest-files#a-start-by-an-event).

Druks keeps the ID of each comment and each message that a step sends.
`author_is_bot` is true when the event has one of these IDs. Meta can send the
event of a message before it answers the step that sent the message. That
event has `author_is_bot: false`.

### Read the figures of an Instagram post

The watcher `instagram-post-results` checks the accounts each hour, while a
workflow, an app or a Python subscriber takes the event. It
publishes `instagram.result_due`
when a post reaches 48 hours and again at seven days. A new `druks.toml`
enables the service for the watcher, the first poll publishes nothing, and a
post that reached both ages before a poll gives one result, as for
[Postiz](/services/postiz#read-the-figures-of-a-post-after-48-hours-and-seven-days).
A poll reads the figures of at most 10 posts of all the accounts together,
the posts that became due first.
The install needs
`instagram_manage_insights`, `instagram_basic` and `pages_read_engagement`.

The event uses the same `live_post` as a comment on the post,
`instagram:<media ID>`. `hours` gives the age (48 or 168). `observed_at` gives
the time of the read. For photos, videos, carousels and Reels, the event gives
`views`, `likes`, `comments` and `shares`. A figure is null when Meta does not
give it. See
[Instagram Media Insights](https://developers.facebook.com/documentation/instagram-platform/reference/instagram-media/insights).

### Answer a comment from a step

A step of a workflow answers a comment with a call of the client, with the grant
of the install. It needs no box and no sign-in:

```yaml
apiVersion: druks/v1
kind: Workflow
name: answer-a-comment
runs:
  onEvent:
    instagram.message_received:
      when: "{{ event.direction == 'in' and event.kind == 'comment' }}"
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

### Publish a post from a step

`instagram.publish_post` publishes now. Give `account` the ID of an Instagram
account of the card, as a field of type `instagram` holds it. Give `text`
the caption. The call needs `file`: give a JPEG picture
or an MP4 or MOV video. Instagram publishes a video as a reel. For a video,
you can give a JPEG picture as `cover`.

This step saves the answer on a record with the text fields `live_post` and
`url` and the time field `published_at`.

```yaml
- name: publish
  call: instagram.publish_post
  once: true
  with:
    account: "{{ record.account }}"
    text: "{{ record.text }}"
    file: "{{ record.file }}"
    cover: "{{ record.cover }}"
  outputs:
    - {name: live_post}
    - {name: url}
    - {name: published_at, type: time}
```

`live_post` matches the key in each comment event for the post. On Instagram
it is `instagram:<media ID>`. `url` is the permanent address of the post.
`published_at` is the time when Meta published it, in UTC.

Meta reads the file from Druks. Make the webhook address of Druks reachable
from the internet. Each link gives anyone who has it access to one file for
one hour. Druks waits up to five minutes for Instagram to prepare the file.
See Meta's [publishing guide](https://developers.facebook.com/documentation/instagram-platform/content-publishing)
and [file requirements](https://developers.facebook.com/documentation/instagram-platform/instagram-graph-api/reference/ig-user/media).

Use [`once: true`](/manifest-files#a-step-that-calls-a-client) so a restart
does not repeat a call that lost its answer. Check the account before you
retry a failed run. A retry can publish the post twice. When Meta publishes
the post but does not give its address, the step fails, and its message gives
the ID of the post.

### Instagram in a Python app

`Instagram.get_client()`, from `druks.services.instagram`, gives the client of
the accounts of the card, with the grant of the install. Besides the two
replies, `get_comment(account, comment_id, fields="timestamp")` reads the
time of a comment. Use `fields="from"` to read its author.
`publish_post(account, text, file, cover=None)` publishes a post, and
`list_due_results(position)` is the call of the watcher, as for
[Postiz](/services/postiz#postiz-in-a-python-app). When Meta refuses a
request, or the account is not an account of the card, the client raises
`MetaError`, from `druks.services.meta`. Its message names the request, and
Meta's status, message, and details.

Meta takes no idempotency key. An answer that runs again sends it again. The
client calls version `v27.0` of the Graph API.

## Facebook Pages

`facebook_pages` covers the Facebook Pages of one person. Druks receives the
comments on their posts and their messages in Messenger, and a workflow answers
a comment in public or in a private message. A workflow publishes posts, and
Druks reads the figures of each post. It does not need an Instagram
account or the `instagram` card. The grant belongs to the installation, not to
a person, so nobody signs in for a run.

### Connect the Pages

1. In your Meta app, add the redirect URL of Facebook Login: the address of the
   dashboard, then `/api/oauth/callback`.
2. On the Facebook Pages card in **Settings → Connections**, paste
   the **App ID** of the app as the client ID, its **App secret** from **App
   settings → Basic** as the client secret, and a **Verify token**: a string of
   your choice.
3. Select **Continue to Facebook Pages**. Sign in to Facebook as a person who
   manages each Page. In the window of Meta, pick the Pages, and allow the access.

The install asks for these permissions:

- `pages_show_list` lists the Pages of the person.
- `business_management` adds the Pages that a business portfolio owns to that
  list.
- `pages_manage_metadata` subscribes the Meta app to each Page.
- `pages_read_engagement` reads the content of each Page.
- `pages_read_user_content` reads the comments of other people on the posts of
  each Page.
- `pages_manage_engagement` answers the comments in public.
- `pages_messaging` receives the messages in Messenger, and answers a comment
  in a private message.
- `pages_manage_posts` publishes posts on each Page.
- `read_insights` reads the insights of each Page and its posts.

After the sign-in, Druks lists the
[Pages of the person](https://developers.facebook.com/docs/graph-api/reference/user/accounts/),
and keeps each Page on which the person has the task `MANAGE`. Druks then
subscribes the Meta app to the fields `feed`, `messages`, and `message_echoes`
of each Page that it keeps, with
[`POST /<page ID>/subscribed_apps`](https://developers.facebook.com/docs/graph-api/webhooks/getting-started/webhooks-for-pages/)
and the token of the Page. Without the subscription, Meta sends nothing. When
no Page is left, or Meta refuses a subscription, the install fails, and Druks
keeps no grant.

The card shows each Page name. A field of type `facebook_pages` holds
[one of these Pages](/manifest-files#a-service-that-lists-accounts).
If the card shows an ID, install the service again to get the name.
**Disconnect** on the card ends the grant in Druks, not in Meta.

### What the Facebook Pages grant permits

The grant lets a workflow publish text, pictures and videos on each Page of
the card. The person who installs must have the task `CREATE_CONTENT` on
the Page to publish there.

The grant is the access token of each Page of the card. A token reaches its own
Page with the permissions above, and does not end. Druks does not keep the
token of the person who installed.

### Receive Page comments and messages

In the App Dashboard, set the callback URL
`https://<webhook-host>/_external/facebook_pages/events/` for the object
**Page**, with the verify token of the card, and subscribe to the fields
**feed**, **messages**, and **message_echoes**. Druks checks each delivery as
it does for [Instagram](#receive-comments-and-messages), with the client secret
of the Facebook Pages card. It ignores the events of a Page that the card does
not cover.

Druks publishes `facebook_pages.message_received` for each new comment and each
message of the Page. The event has the fields of `instagram.message_received`,
with these values:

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
  Meta also sends each message that the Page sends. Druks publishes it with the
  direction `out`, and `person` is the person who gets it. Meta names the app
  that sent the message. `author_is_bot` is true when that app is the Meta app
  of the card, also for a message that another program sends with that app.

Of the changes of `feed`, only a new comment publishes: the `item` `comment`
with the `verb` `add`. Druks skips comments that the Page writes directly on
a post or in reply to its own comments. A comment or a message with no text,
such as a photo or a sticker alone, publishes nothing. See the
[webhooks of Pages](https://developers.facebook.com/docs/graph-api/webhooks/getting-started/webhooks-for-pages/).

### Read the figures of a Facebook Page post

The watcher `facebook-pages-post-results` checks the Pages each hour, while a
workflow, an app or a Python subscriber takes the event. It
publishes `facebook_pages.result_due`
when a post reaches 48 hours and again at seven days. A new `druks.toml`
enables the service for the watcher, the first poll publishes nothing, and a
post that reached both ages before a poll gives one result, as for
[Postiz](/services/postiz#read-the-figures-of-a-post-after-48-hours-and-seven-days).
A poll reads the figures of at most 10 posts of all the Pages together, the
posts that became due first.
The install needs
`read_insights`, `pages_read_engagement` and `pages_manage_engagement`.

The event uses the same `live_post` as a comment on the post,
`facebook:<post ID>` without the Page ID. `hours` gives the age (48 or 168).
`observed_at` gives the time of the read. The event gives `views`, `likes`,
`comments` and `shares`. A figure is null when Meta does not give it. See
[Page Insights](https://developers.facebook.com/docs/graph-api/reference/insights/).

### Answer a Page comment from a step

A step calls the client of `facebook_pages` as it calls the client of
`instagram`: see [Answer a comment from a step](#answer-a-comment-from-a-step).
`account` is the ID of a Page of the card.

- `send_private_reply(account, comment_id, text)` sends `text` in a message in
  Messenger to the person who wrote the comment, as a
  [private reply](https://developers.facebook.com/docs/messenger-platform/discovery/private-replies).
- `reply_to_comment(account, comment_id, text)` answers the comment with the
  comment `text`, on the
  [comments](https://developers.facebook.com/docs/graph-api/reference/object/comments/)
  of the comment.

Each call gives the ID that Meta gives the message or the reply as
`message_id`, and fails as the calls of Instagram do.

### Publish a Page post from a step

Use `facebook_pages.publish_post` as in
[Publish a post from a step](#publish-a-post-from-a-step) for Instagram.
Give `account` the ID of a Page of the card, as a field of type
`facebook_pages` holds it. For text alone, omit `file` and
`cover`. For `file`, give a JPEG, PNG, BMP, GIF or TIFF picture, or an MP4 or
MOV video. Only a video takes a `cover`. Use one of the picture types above.

Meta reads the picture or video at the webhook address of Druks, through a
link that ends after one hour, as for Instagram. Druks sends
the cover with the video request. Druks waits up to five minutes for the
Page to list the video post. The answer has the same fields as on Instagram.
`live_post` is `facebook:<post ID>`, as in the comment event.
See Meta's [Page posts](https://developers.facebook.com/documentation/pages-api/posts),
[photos](https://developers.facebook.com/docs/graph-api/reference/page/photos/)
and [videos](https://developers.facebook.com/docs/graph-api/reference/page/videos/).

### Facebook Pages in a Python app

`FacebookPages.get_client()`, from `druks.services.facebook_pages`, gives the
client of the Pages of the card, with the grant of the install. Besides the two
replies, `get_comment(account, comment_id, fields="from")` reads the author
of a comment. `publish_post(account, text, file=None, cover=None)` publishes a
post, and `list_due_results(position)` is the call of the watcher. When Meta
refuses a request, or the Page is not a Page of the
card, the client raises `MetaError`, from `druks.services.meta`.
