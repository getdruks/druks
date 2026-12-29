---
title: "Choose where to receive notifications"
---

To see what needs your attention in Druks, open the [Inbox](/use/inbox).

When Slack is connected, open **Settings → Preferences → Notifications**. Choose a [linked Slack account](/use/slack) for direct messages or a channel the bot has joined. Direct messages are the default and the fallback if the channel becomes unavailable.

If Slack messages have no links to Druks, ask an admin to set [`urls.endpoint`](/operate/network).

## What you receive

| Event | Action |
| --- | --- |
| Subscription disconnected or Anthropic login expires within three days | Reconnect in **Settings → Providers**. |
| [Workflow with its own web chat](/use/workflows#where-results-go) finished | Open the chat to see the result. |
| Run failed | Open the run to see the failure. |
| [Usage limit](/use/limits) delays a run by more than six hours | Check the next attempt in your timezone. A new time can trigger another notice. |
| [Credit of an API key](/use/limits) used up | An admin adds credit at the provider or enters another key. Each admin gets one notice, even if several runs wait. |
| Run needs a decision | Use the buttons or open the run. A missed deadline fails the run. |
| Skill sync failed | Ask an admin to check **Inbox → Updates**. Druks sends at most one notice per collection every 24 hours. |
| Shared browser profile signed out | An admin must sign in again. Each admin gets at most one alert per profile per day. |

## Who gets the message

A run reports failures and long waits in its active chat. Druks also alerts the owner for scheduled Chat tasks, failures in [automatically created web chats](/use/workflows#where-results-go) and runs without a chat. The default account receives notices for runs without an account.

Questions go to a named approver first. Otherwise, check the chat that started the run or its status thread. Outside Chat, a run with a subject can alert its owner directly. A delivery failure leaves the question open.

[Workflow status](/build/channels/status) uses a single message that changes as work progresses.
