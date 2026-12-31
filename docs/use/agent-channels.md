---
title: "Connect an agent to a channel"
sidebarTitle: "Agent channels"
---

An admin can give an **Everyone** agent one channel of each type.

| Channel | Prepare first | Who can reach the agent |
| --- | --- | --- |
| Slack | [Invite the bot](/operate/slack) | Team members who mention `@Druks` |
| WhatsApp | [Link a public Bot’s number](/services/waha-number) | [People the number accepts](/use/whatsapp) |
| Phone | [Connect Twilio and Voice](/services/calls) | Anyone who calls the number |

**Linking a phone number replaces its Twilio voice URL.** Check where it routes calls first.

1. Open **Studio → Agents**, edit the agent and select **Channels**.
2. Select **Add channel**, then choose the type and address. If a row says **Needs a number** or **Needs a Slack channel**, edit that row instead.
3. Add instructions for this channel, if needed. The agent reads them after its own instructions, only on that channel.
4. For WhatsApp or Phone, select **Apps a guest can use**. See [guest access](#guest-access) before granting access.
5. Select **Add channel** or **Done**, then **Save changes**. Check that the row shows the number or Slack channel.

## Guest access

The agent uses the number’s account without personal sign-ins. Select an app to let guests list their own [guest records](/build/yaml/guests), use available add, edit and delete actions, and start on-demand workflows on their rows.

Without selected apps, a phone agent can talk but has no Druks tools. WhatsApp keeps the public Bot’s guest tools. Slack uses the team member’s apps and sign-ins.

## Remove a channel

Edit its row, select **Remove channel** and save the agent. This frees a [phone number](/services/calls#link-a-number) or Slack channel. WhatsApp callers return to the public Bot.
