---
title: "Telegram"
description: "Connect a Telegram bot, receive its updates, and see what its token permits."
---

Druks has one Telegram service: `telegram`. It acts with the token of one
Telegram bot. It is in an installation when an enabled app uses it or
`[services.telegram]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect a bot

1. In Telegram, send `/newbot` to [@BotFather](https://t.me/BotFather), and
   give the bot a name and a username. BotFather answers with the token of the
   bot. See
   [Creating a new bot](https://core.telegram.org/bots/features#creating-a-new-bot).
2. Make up a webhook secret token: 1 to 256 letters, digits, `_`, and `-`, such
   as the output of `openssl rand -hex 32`.
3. On the Telegram card in **Settings → Connections → Services**, paste the
   token as the API key, and the secret as the webhook secret token.

Druks checks the token with
[`getMe`](https://core.telegram.org/bots/api#getme), and the card shows the
username of the bot.

## What the token permits

The token acts as the bot in each chat that the bot is in. Telegram gives no
token with less, so `telegram` gives no names for `access`.

A bot cannot start a chat. A person sends the bot a message first, or adds the
bot to a group. Until then, Telegram refuses each message of the bot to that
person. See
[How are bots different from users](https://core.telegram.org/bots#how-are-bots-different-from-users).

In a group, the bot runs in
[privacy mode](https://core.telegram.org/bots/features#privacy-mode). It gets
only the commands for it, the replies to its messages, and the service
messages. A bot that is an admin of the group gets each message. To give the
bot each message of each group, send `/setprivacy` to BotFather, and then add
the bot to the group again.

Telegram takes the token in the path of each request, and the secrets proxy
puts a secret only in a header. So `telegram` declares no host. The check
refuses `telegram.api_key` in the `secrets` of a step, and no box gets the
token. A Python app uses it.

## Receive updates

An app registers the webhook of Druks with `set_webhook`. Telegram then sends
each update of the types that the app names to
`https://<webhook-host>/_external/telegram/updates/`, with the webhook secret
token in the `X-Telegram-Bot-Api-Secret-Token` header. Druks refuses each
update without that token. Telegram sends updates only to an HTTPS address on
the port 443, 80, 88, or 8443, so set `urls.webhook_host`, or `urls.endpoint`,
before an app registers the webhook. See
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

A workflow starts on it with `onEvent`, such as
`telegram.update_received: {when: "{{ event.update_type == 'message' }}"}`. See
[A start by an event](/manifest-files#a-start-by-an-event).

## Telegram in a Python app

`Telegram.get_client()`, from `druks.services.telegram`, gives the client of
the bot. It makes these calls of the
[Bot API](https://core.telegram.org/bots/api). Each call sends Telegram's
parameters as they are, and returns the `result` of Telegram's answer. `params`
holds the other parameters of the method, such as `{"parse_mode": "HTML"}`:

- `send_message(chat_id, text, params=None)`:
  [sendMessage](https://core.telegram.org/bots/api#sendmessage)
- `edit_message_text(chat_id, message_id, text, params=None)`:
  [editMessageText](https://core.telegram.org/bots/api#editmessagetext)
- `send_document(chat_id, file_name, content, params=None)`:
  [sendDocument](https://core.telegram.org/bots/api#senddocument), which
  uploads `content` in one request of at most 50 MB
- `set_webhook(allowed_updates, params=None)`:
  [setWebhook](https://core.telegram.org/bots/api#setwebhook), with the
  address of Druks and the webhook secret token of the card. `allowed_updates`
  names the types of update that the bot gets, such as
  `["message", "callback_query"]`.
- `delete_webhook(params=None)`:
  [deleteWebhook](https://core.telegram.org/bots/api#deletewebhook)

Telegram takes no idempotency key. A send that runs again sends the message or
the file again, so send in a step of its own with no `retries`. Telegram
refuses an edit that changes nothing, so an edit that runs again raises
`TelegramError`.

When Telegram refuses a request, the client raises `TelegramError`, from
`druks.services.telegram`. Its message names the method, and Telegram's status
and description, such as `Bad Request: can't parse entities` for a text that
does not fit its `parse_mode`. When Druks cannot reach Telegram, the message
names the method and the kind of the error. No message quotes the URL of the
request, which holds the token. The client sends each request once, so a 429 of
the [limits](https://core.telegram.org/bots/faq#my-bot-is-hitting-limits-how-do-i-avoid-this)
raises `TelegramError` too.
