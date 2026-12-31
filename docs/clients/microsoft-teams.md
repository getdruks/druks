---
title: "Microsoft Teams client"
---

Pass the user’s [connected account](/build/python/oauth#read-a-connection) as `connection`.

```python
from druks.services.microsoft_teams import MicrosoftTeams

client = await MicrosoftTeams.get_client(connection)
```

[API reference](https://learn.microsoft.com/en-us/graph/api/resources/teams-api-overview)

- `list_joined_teams()`
- `list_channels(team_id)`
- `list_messages(team_id, channel_id, params=None)`
- `get_next_page(next_link)`
- `get_message(team_id, channel_id, message_id)`
- `list_replies(team_id, channel_id, message_id)`
- `send_message(team_id, channel_id, body)`
- `send_reply(team_id, channel_id, message_id, body)`

Use the team, channel and parent message IDs for a reply. Check the thread before retrying a post.

[Microsoft setup](/services/microsoft)
