---
title: "Discord"
---

## Connect a bot

1. In the [Developer Portal](https://discord.com/developers/applications) of
   Discord, create an app. See
   [Getting started](https://docs.discord.com/developers/quick-start/getting-started).
2. On the **Bot** page of the app, under **Token**, click **Reset Token**, and
   copy the token. Discord shows it once.
3. To read the text of messages, turn on **Message Content Intent** under
   **Privileged Gateway Intents** on the same page.
4. On the **Installation** page, under **Default Install Settings**, give
   **Guild Install** the scope `bot` and the permissions that your apps need:
   - **View Channels** and **Read Message History** for `list_messages`
   - **Send Messages** for `create_message`, and **Read Message History** for
     a reply
   - **Attach Files** for `create_message` with `files`
5. Open the **Install Link** of the same page, and add the bot to your server.
   A person with the **Manage Server** permission in the server adds it.
6. Paste the token as the API key on the Discord card in **Settings → Connections**.

Druks checks the token with
[`GET /users/@me`](https://docs.discord.com/developers/resources/user#get-current-user),
and the card shows the username of the bot.

## Access

The token works in every server that has installed the bot.
A channel ID selects where to act. To keep the bot out of other channels, deny **View Channels** there.
See [Discord permissions](https://docs.discord.com/developers/topics/permissions).

Without **Read Message History** in a channel, `list_messages` gets no
messages, and Discord gives no error.

Message Content Intent is a privileged intent. Without it, Discord gives empty
`content`, `embeds`, `attachments`, and `components`, and no `poll`, in each
message that `list_messages` gets. The bot still reads the messages that it
sends, its direct messages, and the messages that mention it. When the app is
in 100 servers or more, Discord must verify the app and approve the intent.
See
[Message Content Intent](https://docs.discord.com/developers/events/gateway#message-content-intent).

[Discord client](/clients/discord)
