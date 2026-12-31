---
title: "When the bot does not answer in Teams"
---

## Check your message

1. Send a personal message or tag the bot in a team channel. The bot ignores group chats.
2. If the bot sent a link, [connect your Microsoft Teams account](/use/teams).
3. If a file download failed, send it again in personal chat. File links expire. For repeated failures, ask your admin to check the logs and [bot authentication](/services/teams-bot).

## Check the bot as an administrator

| Symptom | Action |
| --- | --- |
| No request reaches Druks | Check that Teams can reach `https://<webhook-host>/_external/msteams/messages/` from the internet. |
| HTTP 401 on incoming messages | Check the Microsoft Teams channel health in Azure Bot. Use the same app registration and client ID as the [Microsoft Teams card](/services/microsoft). |
| `invalid_client` in the logs | Create a new client secret in Microsoft Entra and paste it into the Teams card. |
| The agent cannot read a channel thread | Ask the team owner to add the bot and accept the read permission. For a shared or private channel, add the bot to that channel too. |
