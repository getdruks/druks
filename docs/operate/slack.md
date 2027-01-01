---
title: "Assign agents to Slack channels"
---

1. As an admin, [connect Slack](/services/slack) and invite the bot to the channel.
2. [Add the Slack channel](/use/agent-channels) to an **Everyone** agent. Each channel can have only one assignment.
3. Start a new thread with `@Druks` and a request. The assigned agent replies.

Naming an agent overrides the channel assignment. An existing thread keeps its own agent. See [Slack conversations](/use/slack).

## Scheduled reports

A [schedule](/use/schedules) can post to a channel. **Everyone in the channel can read the reports.** Each run is one thread under a card from Druks.

- **A workflow** posts its card when the run starts. Its steps, questions, report and any failure are replies in the thread.
- **An agent task** posts its card when it has a report or fails. A task with nothing to report posts nothing.

A question in the thread mentions the person who made the schedule. Only that person can answer it. Tag `@Druks` in the thread to reach the agent of that run.

The [agent page](/use/schedules#check-the-last-run) lists the runs of the schedule.

## Agent pictures

Slack needs the [`chat:write.customize` scope](/services/slack) to show the agent’s name and picture on replies, questions, approvals and run status messages. The default bot keeps the app’s name and picture.

**Pictures are public at `/media/<file-id>` on the webhook host.** Select **Upload a picture** in the agent editor and choose PNG, JPG or GIF. **Remove picture** restores the app picture.

## Allow automations

**Only accept trusted input.** An accepted Slack workflow or bot can send user-provided text to an agent that uses the [default account’s](/operate/teams) subscription and connections.

The first mention from an automation waits for approval. Open **Chat Settings → Channels → Slack → Automations**. Select **Accept** to answer the first request and later mentions. **Remove** requires approval again. Druks ignores untagged messages from automations.

Answer questions from these runs in [Inbox → Needs you](/use/inbox). Their Slack buttons are unavailable.
