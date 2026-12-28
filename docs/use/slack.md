---
title: "Talk to an agent in Slack"
sidebarTitle: "Slack"
---

1. Ask an admin to [connect Slack](/services/slack).
2. Open **Settings → Connections → Slack**. Select **Connect** beside **Your account** and sign in to the same workspace.
3. Send the bot a direct message. For example, if you have an agent named **Security engineer**, type `@Druks Security engineer check this PR`. You have a separate conversation with each agent.

If you wrote before signing in, use the private link within ten minutes. Druks then answers the original message. Other Druks apps can use your Slack sign-in until you select **Disconnect**.

## Replies to workflow results

When [Druks opens a thread for your workflow](/use/workflows#where-results-go), reply there without a tag. Each run has its own conversation. In a channel, other people still need to tag the bot.

In direct messages, replies in other threads stay in your conversation with that agent.

## Channel threads

Invite the bot and tag it in a message. The reply appears in that thread. Each person has a separate conversation, but everyone can read the replies.

- Put the agent’s name immediately after the tag. The longest matching name wins, regardless of case.
- A named agent takes over the thread for everyone. Later tags such as `@Druks make it shorter` go to that agent. To switch, name another agent you can use.
- A reply to a scheduled report goes to the agent that posted it. A new thread uses the [channel agent](/operate/slack) if one is assigned. Otherwise the default bot answers.
- In a thread you started, tag every request or ask the agent to accept replies without a tag. That choice follows you in this thread until you reverse it. To switch agents, always use a tag.

## Files

In a direct message, send a file with or without text. Druks transcribes audio and passes images up to 25 MiB directly to the agent. Larger images and other files reach it as sandbox links. The agent can show images in a reply. It cannot attach files.
