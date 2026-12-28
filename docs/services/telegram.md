---
title: "Telegram"
---

## Connect a bot

1. In Telegram, send `/newbot` to [@BotFather](https://t.me/BotFather), and
   give the bot a name and a username. BotFather answers with the token of the
   bot. See
   [Creating a new bot](https://core.telegram.org/bots/features#creating-a-new-bot).
2. Generate a webhook secret token with 1 to 256 letters, digits, `_`, and `-`, such
   as the output of `openssl rand -hex 32`.
3. On the Telegram card in **Settings → Connections**, paste the
   token as the API key, and the secret as the webhook secret token.

Druks checks the token with
[`getMe`](https://core.telegram.org/bots/api#getme), and the card shows the
username of the bot.

## Access

The token acts as the bot in every chat it joins.
A user must [message the bot](https://core.telegram.org/bots#how-are-bots-different-from-users) or add it to a group before the bot can reply.

In a group, the bot runs in
[privacy mode](https://core.telegram.org/bots/features#privacy-mode). It gets
only the commands for it, the replies to its messages, and the service
messages. A bot that is an admin of the group gets each message. To give the
bot each message of each group, send `/setprivacy` to BotFather, and then add
the bot to the group again.

Use the Python client for Telegram. Its API requires the token in the URL path. The sandbox proxy supplies headers only.
YAML steps reject `telegram.api_key` in `secrets`.

[Telegram events](/events/telegram) · [Telegram client](/clients/telegram)
