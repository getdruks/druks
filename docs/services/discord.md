---
title: "Discord"
description: "Connect a Discord bot, and see what its token permits."
---

Druks has one Discord service: `discord`. It acts with the token of one
Discord bot. It is in an installation when an enabled app uses it or
`[services.discord]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect a bot

1. In the [Developer Portal](https://discord.com/developers/applications) of
   Discord, create an app. See
   [Getting started](https://docs.discord.com/developers/quick-start/getting-started).
2. On the **Bot** page of the app, under **Token**, click **Reset Token**, and
   copy the token. Discord shows it once.
3. To read the text of messages, turn on **Message Content Intent** under
   **Privileged Gateway Intents** on the same page. See
   [What the token permits](#what-the-token-permits).
4. On the **Installation** page, under **Default Install Settings**, give
   **Guild Install** the scope `bot` and the permissions that your apps need:
   - **View Channels** and **Read Message History** for `list_messages`
   - **Send Messages** for `create_message`, and **Read Message History** for
     a reply
   - **Attach Files** for `create_message` with `files`
5. Open the **Install Link** of the same page, and add the bot to your server.
   A person with the **Manage Server** permission in the server adds it.
6. Paste the token as the API key on the Discord card in **Settings →
   Connections → Services**.

Druks checks the token with
[`GET /users/@me`](https://docs.discord.com/developers/resources/user#get-current-user),
and the card shows the username of the bot.

## What the token permits

The token acts as the bot in each server that added it. In each channel, the
bot does what its permissions in that server and that channel permit. A
channel id does not narrow the token: an app that knows the id of another
channel can read it and post in it, when the bot can. Discord gives no token
with less, so `discord` gives no names for `access`. To keep the bot out of a
channel, deny **View Channels** to the bot in the permissions of that channel.
See [Permissions](https://docs.discord.com/developers/topics/permissions).

Without **Read Message History** in a channel, `list_messages` gets no
messages, and Discord gives no error.

Message Content Intent is a privileged intent. Without it, Discord gives empty
`content`, `embeds`, `attachments`, and `components`, and no `poll`, in each
message that `list_messages` gets. The bot still reads the messages that it
sends, its direct messages, and the messages that mention it. When the app is
in 100 servers or more, Discord must verify the app and approve the intent.
See
[Message Content Intent](https://docs.discord.com/developers/events/gateway#message-content-intent).

A step of an App file that lists `discord.api_key` in `secrets` holds the whole
reach of the token. The secrets proxy puts in the token only on requests to
`discord.com`, so the token never enters the box. The step sends
`Authorization: $DISCORD_API_KEY`, and the proxy puts `Bot` before the token.
The step also sends a `User-Agent` such as
`DiscordBot (https://example.com, 1.0)`. Discord can block a request without
one. See [User Agent](https://docs.discord.com/developers/reference#user-agent).

## Discord in a Python app

`Discord.get_client()`, from `druks.services.discord`, gives the client of the
bot. It makes these calls of version 10 of the
[Discord HTTP API](https://docs.discord.com/developers/reference). Each call
sends Discord's JSON as it is, and returns Discord's answer. An id is a
string, such as `"1100000000000000001"`:

- `list_messages(channel_id, params=None)`:
  [Get Channel Messages](https://docs.discord.com/developers/resources/message#get-channel-messages),
  at most 100 messages, the newest first. `params` holds Discord's `limit` and
  one of `before`, `after`, and `around`.
- `create_message(channel_id, body, *, files=())`:
  [Create Message](https://docs.discord.com/developers/resources/message#create-message).
  A `message_reference` in `body` makes the message a reply. `files` holds the
  name and the bytes of each file.
- `edit_message(channel_id, message_id, body)`:
  [Edit Message](https://docs.discord.com/developers/resources/message#edit-message),
  of a message that the bot posted

Discord gives no cursor. For the page before, pass the id of the oldest
message of a page as `before`. Keep the `id` of each message that
`create_message` returns, to edit the message or to reply to it.

A message of the client notifies no one unless `body` names its
`allowed_mentions`. Without them, Discord notifies each user, each role, and
`@everyone` that the text names, and parses an edit again. So the client sends
`"allowed_mentions": {"parse": []}` in each create and each edit that names
none, and text that an agent writes stays text. To notify a person, pass
`"allowed_mentions": {"users": ["<user id>"]}`. A reply notifies its author
only with `"replied_user": true`. See
[Allowed Mentions](https://docs.discord.com/developers/resources/message#allowed-mentions-object).

Discord takes each file of at most 20 MiB, or more in a server with a Boost
Tier, and at most 25 MiB in one message. See
[Uploading Files](https://docs.discord.com/developers/reference#uploading-files).

A create that runs again posts the message again. Discord takes a `nonce` of
at most 25 characters with `"enforce_nonce": true` in `body`. For a few
minutes, Discord then answers a second create of the bot with the same nonce
with the first message, and posts nothing. So give the same nonce each time
that a step posts the same message.

When Discord refuses a request, the client raises `DiscordError`, from
`druks.services.discord`. Its message names the request, the status, and
Discord's error JSON, such as the code `50013` when the bot lacks a permission
in the channel. The client sends each request once, so a 429 of the
[rate limits](https://docs.discord.com/developers/topics/rate-limits) raises
`DiscordError` too, with the `retry_after` and the `global` of Discord's JSON.
After 10,000 answers of 401, 403, or 429 in 10 minutes, Discord blocks the
address of Druks for a time. See
[Invalid Request Limit](https://docs.discord.com/developers/topics/rate-limits#invalid-request-limit-aka-cloudflare-bans).
