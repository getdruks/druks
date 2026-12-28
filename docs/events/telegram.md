---
title: "Telegram events"
---

Set `urls.webhook_host` or `urls.endpoint` to use a public HTTPS address on port 443, 80, 88 or 8443. Register the webhook with [`set_webhook`](/clients/telegram). Telegram sends the requested update types to
`https://<webhook-host>/_external/telegram/updates/`, with the webhook secret
token in the `X-Telegram-Bot-Api-Secret-Token` header. Druks refuses each
update without that token. See
[setWebhook](https://core.telegram.org/bots/api#setwebhook).

Druks publishes each update as `telegram.update_received`, with these fields:

- `update_id`: the id of the update. Telegram sends an update again when Druks
  answers it with an error. Druks publishes an `update_id` once in 24 hours.
- `update_type`: the one optional field that the update holds, such as
  `message` or `callback_query`
- `chat_id` and `message_id`: the chat and the message of the update. A
  callback query gives the message of its button. An update that names no
  chat, such as an inline query, gives `null` for both. An update about a
  member of a chat gives no `message_id`.
- `update`: the [Update](https://core.telegram.org/bots/api#update) as
  Telegram sends it

To run a workflow for messages, include
`telegram.update_received: {when: "{{ event.update_type == 'message' }}"}` in [`runs.onEvent`](/build/yaml/events).

[Telegram setup](/services/telegram)
