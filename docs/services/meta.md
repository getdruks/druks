---
title: "Meta"
description: "Connect a business phone number of the WhatsApp Cloud API, and see what its access token reaches."
---

Druks has one Meta service: `whatsapp_cloud`. It sends WhatsApp messages from
one business phone number through Meta's official
[WhatsApp Cloud API](https://developers.facebook.com/documentation/business-messaging/whatsapp/about-the-platform).
It receives the messages to that number and the statuses of the messages that
the number sent. It acts with the access token of a system user of your
business portfolio. It is in an installation when an enabled app uses it or
`[services.whatsapp_cloud]` in `druks.toml` turns it on. See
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
`WhatsappCloudError`, from `druks.services.whatsapp_cloud`. Its message names
the request, and Meta's status, message, and details. See the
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
