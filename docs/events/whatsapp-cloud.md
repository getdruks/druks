---
title: "WhatsApp Cloud events"
---

1. On the [WhatsApp Cloud card](/services/whatsapp-cloud), enter the **App secret** from Meta’s **App settings → Basic** and choose a **Verify token**.
2. In Meta’s **Use cases → Customize → Configuration**, enter `https://<webhook-host>/_external/whatsapp_cloud/events/` and the same verify token. Meta checks the URL when you save it.
3. Subscribe to **messages**.

Druks verifies each `X-Hub-Signature-256` signature with the app secret. It accepts events only for the phone number on the card.

## Incoming messages

`whatsapp_cloud.message_received` includes `message_id`, `type` and the [original message](https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/reference/messages) in `message`.

- `sender` is the sender’s phone number, or `null` if a username hides it.
- `sender_user_id` is the sender’s [business-scoped user ID](https://developers.facebook.com/documentation/business-messaging/whatsapp/business-scoped-user-ids).
- `text` contains the message text. For other message types it is `null`.

## Outgoing message status

`whatsapp_cloud.message_status_updated` includes Meta’s original `message_id`, `recipient`, `recipient_user_id` and `status`. Possible statuses are `sent`, `delivered`, `read`, `played` and `failed`. Only a failed message has `error_code` and `error_details` values. Otherwise both are `null`.

## Delivery

To start a workflow, use [`runs.onEvent`](/build/yaml/events).

Meta can retry for up to seven days. Druks discards identical delivery bodies for 24 hours. To avoid handling a message twice, track its `message_id`. Status updates can arrive late or out of order.
