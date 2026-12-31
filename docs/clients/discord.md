---
title: "Discord client"
---

```python
from druks.services.discord import Discord

client = await Discord.get_client()
```

[API reference](https://docs.discord.com/developers/reference)

- [`list_messages(channel_id, params=None)`](https://docs.discord.com/developers/resources/message#get-channel-messages)
- [`create_message(channel_id, body, *, files=())`](https://docs.discord.com/developers/resources/message#create-message)
- [`edit_message(channel_id, message_id, body)`](https://docs.discord.com/developers/resources/message#edit-message)

Keep the message ID for edits. A repeated send can post twice. Check the bot permissions before retrying.

Errors include `DiscordError`.

[Discord setup](/services/discord)
