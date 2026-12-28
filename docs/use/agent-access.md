---
title: "Who can use an agent?"
---

| Who can chat | Who pays |
| --- | --- |
| **Only you** · The owner | Owner’s subscription. Tools without subscription support use the installation API key. |
| **Everyone** · All accounts | Installation API key, then the default account’s subscription. Without either, the turn fails. |

Each person has a separate web chat and sandbox. [Lesson reviews](/use/lessons#when-to-expect-a-proposal) can include chat text in a run visible to the default account. Only private agents can load subscription apps through [Include apps](/operate/models). Workflows run as the requester, who needs app access.

## Make an agent private

An [Agent file](/build/agent-file) always gives **Everyone** access. For other agents, **Only you** requires an owner and no channels. An admin can assign an owner and [remove channels](/use/agent-channels#remove-a-channel).

Check the affected accounts and schedules before saving. Druks stops coworkers’ schedules. The owner keeps their own chats. An admin who makes another person’s agent private loses access.

## What the agent can reach

- A saved agent can use only the services and MCP servers you select. Personal connections use your sign-ins. [Shared servers](/operate/mcp#choose-who-connects) use the configured key or account.
- Chat without a saved agent can use all available connections and enabled MCP servers that can authenticate for you. After a credential change, the next turn gets a new sandbox. Active turns finish in the old one.
- A saved agent’s sandbox key can read your chats, schedules and reminders for that agent. The default Chat key permits Druks tools tagged `agent`. Software Factory builds have a separate tool list.
- [Public WhatsApp bots](/use/whatsapp) use restricted keys and only the Druks MCP server. The number’s admin can also read chats for that number.

See [GitHub identity](/use/github#github-identity) for comments and commits.
